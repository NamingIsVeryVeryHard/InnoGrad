const fs = require('node:fs');
const {sequences, verifyAnswer, flatten, roots} = require('./agent_cases.cjs');

function readTrace(output) {
  const path = `${output}/trace.jsonl`;
  if (!fs.existsSync(path)) return [];
  return fs.readFileSync(path, 'utf8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line));
}

async function captureUI(turn, row) {
  row.ui = await turn.innerText();
  row.frames = await turn.locator('iframe, script').count();
  row.components = await turn.locator('[data-component]').evaluateAll(nodes => nodes.map(node => ({
    component: node.dataset.component, run: node.dataset.run,
    parent: nodes.indexOf(node.parentElement?.closest('[data-component]')),
    text: node.innerText,
  })));
  row.blocks = await turn.locator('[data-block]').evaluateAll(nodes => nodes.map(node => ({
    type: node.dataset.block, text: node.innerText,
    value: node.dataset.block === 'Fact' ? (node.matches('strong') ? node : node.querySelector('strong'))?.innerText : undefined,
  })));
  row.flow = await turn.locator('.teacher-answer > [data-block], .teacher-answer > .teacher-visual > .teacher-view')
    .evaluateAll(nodes => nodes.map(node => node.dataset.block ? 'paragraph' : 'UI'));
  row.uiTree = await turn.ariaSnapshot();
}

module.exports = async function runAgent({page, panel, fixture, output, check, observations, save,
  responseFor, paths, selectConversation, revealEvidence, revoke}) {
  const selected = new Set(process.env.TEST_CASES.split(',').filter(Boolean));
  const ids = sequences.flat().map(task => task.id);
  for (const id of selected) if (!ids.includes(id)) throw new Error(`Unknown case ${id}`);
  const marker = `${output}/inject-invalid-input`;
  const desktop = page.viewportSize();
  page.setDefaultTimeout(10000);
  const shot = name => page.screenshot({path: `${output}/${name}.png`, animations: 'disabled'});
  await page.evaluate(() => {
    window.capturedA2ui = [];
    window.addEventListener('acceptance-a2ui', event => window.capturedA2ui.push(event.detail));
  });
  await shot('assistant');
  for (const sequence of sequences) {
    const last = selected.size ? sequence.findLastIndex(t => selected.has(t.id)) : sequence.length - 1;
    let previous;
    for (const task of sequence.slice(0, last + 1)) {
      const row = {id: task.id, action: task.action ?? 'send', question: task.q, started: new Date().toISOString(),
        expected: task, screenshot: `${task.id}.png`};
      const firstCheck = observations.checks.length;
      const test = (name, actual, expected) => check(`${task.id} ${name}`, actual, expected);
      const firstEvent = readTrace(output).length;
      const start = performance.now();
      try {
        await page.setViewportSize(task.mobile ? {width: 390, height: 844} : desktop);
        if (!previous && await panel.locator('.teacher-chat').getAttribute('data-conversation')) await selectConversation(page, panel, '');
        if (task.fault) fs.writeFileSync(marker, 'once');
        const sending = row.action === 'send';
        if (sending) await panel.getByLabel('你的问题').fill(task.q);
        if (row.action === 'revoke') revoke();
        if (!sending) await panel.getByRole('button', {name:'更多',exact:true}).click();
        const button = sending ? panel.locator('button.send') : panel.locator('nav [aria-current="true"]');
        await page.evaluate(() => { window.capturedA2ui.length = 0; });
        const before = performance.now();
        const [response] = await Promise.all([
          sending ? responseFor(page, paths.turns, 'POST') : responseFor(page, paths.detail), button.click(),
        ]);
        row.status = response.status();
        row.request = response.request().postDataJSON();
        const raw = await response.text();
        row.response = response.headers()['content-type']?.includes('application/json') ? JSON.parse(raw) : raw;
        row.latencyMs = Math.round(performance.now() - before);
        test('HTTP', row.status, 200);
        row.trace = readTrace(output).slice(firstEvent);
        const turn = sending ? row.response.turn : row.response.turns?.at(-1);
        if (!turn?.id) {
          if (sending) {
            await panel.locator('button.send').waitFor();
            await panel.locator('[role="status"]').first().waitFor();
          }
          throw new Error('No completed turn');
        }
        const element = panel.locator(`[data-turn-id="${turn.id}"]`);
        await element.waitFor();
        await panel.locator('button.send').waitFor();
        if (turn.access_revoked) await element.getByText('查询范围已变更，本轮内容不可查看。').waitFor();
        if (turn.answer) await element.locator('.teacher-answer, .answer-error, .answer-sources, .clarification').first().waitFor();
        if (roots(turn.answer).length) {
          await element.locator('.teacher-view').first().waitFor();
          if (flatten(roots(turn.answer)).some(node => node.component.endsWith('Chart'))) {
            await element.locator('.teacher-chart canvas, .bar-comparison .bar-row').first().waitFor({state: 'attached'});
          }
        }
        const focus = element.locator('.teacher-view, .teacher-answer, .bubble.assistant').last();
        await focus.scrollIntoViewIfNeeded();
        await captureUI(element, row);
        test('tool history hidden', await element.locator('.runtime-steps, [aria-label="执行步骤"]').count(), 0);
        if (turn.answer && turn.run_ids.length) {
          const sources = element.locator('.answer-sources');
          test('source references', await sources.locator('.visual-evidence-toggle > summary').count(), turn.run_ids.length);
          test('source order', await sources.locator('.agent-result').evaluateAll(nodes => nodes.map(n => n.id)),
            turn.run_ids.map(id => `agent-run-${id}`));
          test('no parallel evidence panels', await element.locator('.teacher-answer .evidence-details').count(), 0);
        }
        row.a2ui = await page.evaluate(() => window.capturedA2ui);
        if (row.components.length) test('official A2UI messages', row.a2ui.some(batch =>
          batch.some(message => message.createSurface) && batch.some(message => message.updateComponents)), true);
        await shot(task.id);
        if (!task.mobile && row.components.length) {
          await panel.getByRole('button', {name: '全屏'}).click();
          await element.scrollIntoViewIfNeeded();
          await page.evaluate(() => document.fonts.ready);
          await shot(`${task.id}-wide`);
          test('wide viewport fits', await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
          await panel.getByRole('button', {name: '退出全屏'}).click();
        }
        if (sending) {
          test('message', row.request.input.message, task.q.trim());
          test('natural language', row.request.input.mode, 'natural_language');
          if (previous) {
            test('same conversation', row.response.conversation_id, previous.response?.conversation_id);
            test('lock version', row.request.expected_lock_version, previous.response?.conversation_lock_version);
          }
          verifyAnswer(task, row, fixture, test);
          test('no horizontal page overflow', await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
          if (task.view === 'evidence' || task.view === 'Portrait') {
            if (task.view === 'evidence') {
              const records = element.locator('.answer-table tbody tr:visible, .agent-result .paper-item:visible, .agent-result .source-record:visible');
              const published = fixture.overview.rows.filter(row => row.status === 'published');
              test('material rows visible before expanding sources', await records.count(), published.length);
              const titles = await records.allInnerTexts();
              test('visible titles match published records', published.every(row => titles.some(text => text.includes(row.title))), true);
            }
            await revealEvidence(element);
            const portrait = task.view === 'Portrait';
            const proof = element.locator(portrait ? '.agent-result .agent-portrait' : '.agent-result .paper-item, .agent-result .source-record').first();
            await proof.waitFor();
            if (portrait) test('requested portrait', (await proof.innerText()).includes(fixture.studentName), true);
            if (task.view === 'evidence') {
              const evidence = await proof.innerText();
              await proof.locator('.paper-actions a').first().waitFor();
              test('material download', await proof.locator('.paper-actions a').first().getAttribute('href'),
                row.response.results.flatMap(r => r.sources).find(s => s.files?.length)?.files[0]?.download_url);
              test('source visible', fixture.archives.some(r => row.response.results.some(result =>
                result.sources.some(s => s.submission_id === r.id)) && evidence.includes(r.title)), true);
            }
            row.evidenceText = await proof.innerText();
            await proof.scrollIntoViewIfNeeded();
            await shot(`${task.id}-detail`);
          }
        } else {
          test('replayed same turn', turn.id, previous.response?.turn?.id);
          if (row.action === 'revoke') {
            test('revoked', turn.access_revoked, true);
            test('no stale cards', row.response.latest_results, []);
            test('no stale names', row.ui.includes(fixture.studentName), false);
            test('no stale answer', !!turn.answer, false);
            for (const id of previous.response.turn.run_ids) {
              const reply = await page.request.get(new URL(`/api/v1/teacher-agent/runs/${id}`, page.url()).href);
              test('revoked run denied', reply.status(), 404);
            }
          } else {
            const nodes = flatten(roots(turn.answer));
            test('replayed chart', nodes.some(n => n.component.endsWith('Chart')), true);
            test('same authorized native answer and layout', turn.answer, previous.response.turn.answer);
            test('no query on replay', readTrace(output).slice(firstEvent).some(e => e.event === 'mcp_response'), false);
            test('same saved totals', row.response.latest_results.map(r => r.summary.metrics.map(m => m.value)),
              previous.response.results.map(r => r.summary.metrics.map(m => m.value)));
            test('replayed chart rendered', row.components.some(n => n.component.endsWith('Chart')), true);
          }
        }
      } catch (error) {
        row.error = error.message.split('\n')[0];
        test('completed', row.error, 'success');
        const latest = panel.locator('.teacher-turn').last();
        if (!row.ui && await latest.count()) await captureUI(latest, row).catch(() => {});
        row.uiTree ??= await panel.ariaSnapshot().catch(() => null);
        if (!fs.existsSync(`${output}/${row.screenshot}`)) await shot(task.id).catch(() => {});
      } finally {
        fs.rmSync(marker, {force: true});
        row.a2ui ??= await page.evaluate(() => window.capturedA2ui).catch(() => []);
        row.trace ??= readTrace(output).slice(firstEvent);
        row.elapsedMs = Math.round(performance.now() - start);
        row.finished = new Date().toISOString();
        row.checks = observations.checks.slice(firstCheck);
        row.pass = row.checks.length > 0 && row.checks.every(c => c.pass);
        fs.appendFileSync(`${output}/turns.jsonl`, JSON.stringify(row) + '\n');
        console.log(`${task.id} ${row.pass ? 'PASS' : 'FAIL'} ${row.elapsedMs}ms`);
        save();
        previous = row;
      }
    }
  }
  check('no uncaught page errors', observations.pageErrors, []);
};
