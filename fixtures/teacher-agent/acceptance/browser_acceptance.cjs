const assert = require("node:assert/strict");
const fs = require("node:fs");
const {execFileSync} = require("node:child_process");
const {chromium} = require("playwright");
const {roots, flatten} = require("./agent_cases.cjs");

const {accounts, fixture, studentLogin} = JSON.parse(fs.readFileSync(0, "utf8"));
const root = process.env.TEST_WORKSPACE_URL;
const output = process.env.EVIDENCE_DIR;
const invalidReceipt = process.env.TEST_INVALID_RECEIPT === "1";
const liveOutput = process.env.VISUAL_LIVE_SCREENSHOTS;
const statusLabels = {submitted: "已投稿", accepted: "已录用", published: "已发表"};
const observations = {checks: [], phases: {}, console: [], pageErrors: [], failedRequests: [], httpErrors: []};
const paths = {
  turns: /\/api\/v1\/teacher-agent\/conversations\/[^/?]+\/turns$/,
  detail: /\/api\/v1\/teacher-agent\/conversations\/[^/?]+$/,
  conversations: /\/api\/v1\/teacher-agent\/conversations$/,
  runs: /\/api\/v1\/teacher-agent\/runs\/[^/?]+$/,
};
const aliases = new Map();
const uuid = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/ig;
const dateField = {accepted: "acceptance_date", published: "publication_date", submitted: "submission_date"};

function check(name, actual, expected) {
  try {
    assert.deepEqual(actual, expected);
    observations.checks.push({name, pass: true});
  } catch {
    observations.checks.push({name, pass: false, actual, expected});
    console.log(`FAIL ${name}`);
  }
}

function save() {
  const serialized = JSON.stringify(observations, null, 2)
    .replace(uuid, (id) => {
      if (!aliases.has(id)) aliases.set(id, `<id-${aliases.size + 1}>`);
      return aliases.get(id);
    })
    .replace(/http:\/\/127\.0\.0\.1:\d+/g, "<local-origin>");
  fs.writeFileSync(`${output}/browser-observations.json`, `${serialized}\n`);
}

function responseFor(page, pattern, method = "GET") {
  return page.waitForResponse((response) => pattern.test(new URL(response.url()).pathname)
    && response.request().method() === method, {timeout: 150000});
}

function sorted(values) {
  return [...values].sort();
}

function roster(rows) {
  return sorted(rows.map((row) => JSON.stringify(row)));
}

function apiRow(item) {
  return {
    id: item.submission_id, owner: item.student_id, name: item.student_name, degree: item.degree,
    title: item.title, status: item.publication_status, date: item.status_date,
  };
}

function uiRow({name, title}) {
  return {title, name};
}

function expectedSource(row) {
  const {title, status, date} = row;
  return {title, status, date};
}

function sourceRow(cardSource) {
  const {title, publication_status: status, ...fields} =
    Object.fromEntries(cardSource.field_pointers.map(({field, value}) => [field, value]));
  return {title, status, date: fields[dateField[status]]};
}

function filters(spec) {
  return spec?.filters?.map((item) => `${item.field}:${item.operator}:${item.value}`).sort();
}

function metrics(card) {
  return Object.fromEntries((card?.summary?.metrics ?? []).map((item) => [item.key, item.value]));
}

function groups(card) {
  return Object.fromEntries((card?.summary?.breakdown ?? []).map((row) => [
    row.group_key.publication_status, [row.record_count, row.student_count],
  ]));
}

async function snapshot(panel) {
  return {
    status: await panel.locator('[role="status"]').allTextContents(),
    turns: await panel.locator(".teacher-turn").evaluateAll((turns) => {
      const linkText = (node) => node?.firstChild?.textContent;
      const fields = (root) => Object.fromEntries(
        Array.from(root.querySelectorAll(".paper-fields > div"), (entry) => [
          entry.querySelector("dt")?.textContent,
          entry.querySelector("dd")?.textContent,
        ]),
      );
      return turns.map((turn) => ({
        heading: turn.querySelector("h4")?.textContent,
        prompt: turn.querySelector(".bubble.user")?.textContent,
        text: turn.innerText,
        cards: Array.from(turn.querySelectorAll(".agent-result"), (card) => ({
          id: card.id,
          heading: card.querySelector("h4")?.textContent,
          asOf: card.querySelector(".data-as-of time")?.dateTime,
          text: card.textContent,
          metrics: Array.from(card.querySelectorAll(".source-counts > span"), (node) => node.textContent),
          rows: Array.from(card.querySelectorAll(".paper-item"), (row) => ({
            title: linkText(row.querySelector(".paper-title .record-link")),
            name: row.querySelector(".paper-student")?.textContent,
            submissionId: fields(row)["提交编号"],
            actions: Array.from(row.querySelectorAll(".paper-student .record-link, .paper-title .record-link"), linkText),
          })),
          sources: Array.from(card.querySelectorAll(".source-detail"), (row) => {
            const values = fields(row);
            const status = values["发表状态"];
            return {
              title: linkText(row.closest(".paper-item, .source-record")?.querySelector(".paper-title .record-link, strong .record-link")),
              status,
              date: values[{"已发表": "发表日期", "已录用": "录用日期", "已投稿": "投稿日期"}[status]],
            };
          }),
        })),
      }));
    }),
  };
}

async function waitForReady(panel) {
  await panel.locator(".teacher-chat").waitFor();
  const loading = panel.locator(".loading-indicator");
  if (await loading.count()) await loading.last().waitFor({state: "hidden"});
}

async function visualRegion(turn, body) {
  check('turn includes Agent answer', Boolean(body.turn?.answer), true);
  check('legacy visual fields removed', ['visual', 'analysis', 'analysis_notice'].some(k => k in body), false);
  check('answer has no embedded frame', await turn.locator('iframe').count(), 0);
  if (body.turn?.answer) await turn.locator('.teacher-answer, .teacher-view, .answer-sources').first().waitFor();
  await revealEvidence(turn);
  return turn;
}

async function revealEvidence(turn) {
  for (const source of await turn.locator(".visual-evidence-toggle").all()) {
    if (await source.getAttribute("open") === null) await source.locator(":scope > summary").click();
  }
}

async function capture(response, panel, started) {
  const body = await response.json();
  const latencyMs = started == null ? undefined : Math.round(performance.now() - started);
  const latest = body.turn ?? body.turns?.at(-1);
  if (latest?.id) {
    const turn = panel.locator(`[data-turn-id="${latest.id}"]`);
    await turn.waitFor();
    await panel.locator('button.send').waitFor();
    if (latest.run_ids?.length && !latest.access_revoked) {
      if (roots(latest.answer).length) await turn.locator('.teacher-view').first().waitFor();
      await revealEvidence(turn);
      await turn.locator(`#agent-run-${latest.run_ids[0]}`).waitFor({state: 'attached'});
    }
  }
  return {
    latencyMs,
    status: response.status(),
    request: response.request().postDataJSON(),
    body,
    ui: await snapshot(panel),
  };
}

async function login(page, username) {
  const form = page.locator("#auth-form");
  await form.locator('input[name="username"]').fill(username);
  try {
    await form.locator('input[name="password"]').fill(accounts[username]);
  } catch {
    throw new Error("Could not fill the login password field");
  }
  const auth = responseFor(page, /\/api\/v1\/auth\/login$/, "POST");
  await form.getByRole("button", {name: /登录工作台/}).click();
  const response = await auth;
  assert.equal(response.status(), 200);
  const {user} = await response.json();
  await page.locator(".campus-shell").waitFor();
  return user.role;
}

async function logout(page) {
  await page.getByRole("button", {name: "退出登录", exact: true}).first().click();
  await page.locator("#auth-form").waitFor();
}

async function openAgent(page, paperQuery = true) {
  const launcher = page.getByRole("button", {name: "打开 Agent 助手", exact: true});
  if (await launcher.count()) await launcher.click();
  const panel = page.getByRole("dialog", {name: "InnoGrad Agent 对话"});
  await panel.waitFor();
  if (paperQuery) await waitForReady(panel);
  return panel;
}

async function send(page, panel, message, followup = false) {
  await panel.getByLabel("你的问题").fill(message);
  const turn = responseFor(page, paths.turns, "POST");
  const started = performance.now();
  await panel.locator('button.send').click();
  const response = await turn;
  const result = await capture(response, panel, started);
  check(`${message} HTTP`, result.status, invalidReceipt ? 502 : 200);
  check(`${message} request`, result.request.input, {mode: 'natural_language', message});
  if (!invalidReceipt) check(`${message} valid Agent answer`, Boolean(result.body.turn?.answer && !result.body.turn.answer_error), true);
  return result;
}

async function openMore(panel) {
  await panel.getByRole('button', {name:'更多',exact:true}).click();
}

async function refresh(page, panel) {
  const detail = responseFor(page, paths.detail);
  await openMore(panel);
  await panel.locator('nav [aria-current="true"]').click();
  const response = await detail;
  await waitForReady(panel);
  return capture(response, panel);
}

async function selectConversation(page, panel, id) {
  const detail = id ? responseFor(page, paths.detail) : null;
  if (id) {
    await openMore(panel);
    await panel.getByRole('button', {name:'全部历史记录'}).click();
    await panel.locator(`[data-conversation-id="${id}"]`).click();
  } else await panel.getByRole('button', {name:'新对话',exact:true}).click();
  await waitForReady(panel);
  if (detail) return capture(await detail, panel);
}

function revoke() {
  const script = `
import os, sqlite3
with sqlite3.connect(os.environ["TEST_FIXTURE_DB"]) as conn:
    rows = conn.execute(
        "update supervisions set valid_to='2000-01-01T00:00:00+00:00' where teacher_id=?",
        (os.environ["TEST_TEACHER_ID"],),
    )
    assert rows.rowcount == (4 if os.environ.get('TEST_SUITE') == 'agent' else 2), rows.rowcount
`;
  execFileSync("python3", ["-c", script], {stdio: "pipe"});
}

function inspectAggregate(phase, captured, expected, dates, clock) {
  const cards = captured.body.results ?? [];
  const card = cards[0];
  const spec = card?.applied_query;
  const ui = captured.ui.turns.at(-1)?.cards ?? [];
  check(`${phase} HTTP card count`, cards.length, 1);
  check(`${phase} applied spec`, {
    basis: spec?.basis, operation: spec?.operation, dates: spec?.time_range,
    group: spec?.group_by, subject: spec?.distinct_subject, filters: filters(spec),
  }, {
    basis: "current_effective_archives", operation: "aggregate", dates,
    group: ["publication_status"], subject: "paper_record", filters: expected.filters,
  });
  check(`${phase} group counts (records, students)`, groups(card), expected.groups);
  check(`${phase} overall record count`, metrics(card).paper_record_count, expected.total);
  check(`${phase} overall student count`, metrics(card).paper_student_count, expected.students);
  check(`${phase} API data time`, card?.summary?.data_as_of, clock);
  check(`${phase} UI cards bind to HTTP runs`, ui.map((entry) => entry.id),
    cards.map((entry) => `agent-run-${entry.query_run_id}`));
  check(`${phase} UI data time`, ui[0]?.asOf, clock);
  const hasMaterials = card?.items?.length || card?.sources?.length;
  check(`${phase} source totals only when there are no materials`, ui[0]?.metrics, hasMaterials ? [] : [
    `论文申报记录数 ${expected.total}条`, `涉及学生人数 ${expected.students}人`,
  ]);
  const expectedItems = spec?.include?.includes("items") ? expected.rows : [];
  check(`${phase} UI item rows equal HTTP items`, ui.flatMap((entry) => entry.rows.map(uiRow)),
    cards.flatMap((entry) => (entry.items ?? []).map((item) => uiRow(apiRow(item)))));
  check(`${phase} HTTP items match the requested projection`, roster((card?.items ?? []).map(apiRow)),
    roster(expectedItems.map(apiRowFromFixture)));
  check(`${phase} UI items match the requested projection`, roster(ui.flatMap((entry) => entry.rows.map(uiRow))),
    roster(expectedItems.map(uiRow)));
  const sources = spec?.include?.includes("sources") || expectedItems.length ? expected.rows.map(expectedSource) : [];
  check(`${phase} SQL archive and decision proof`, roster((card?.sources ?? []).map(source =>
    [source.submission_id, source.student_id, source.version_id, source.archive_id, source.decision_id])),
    roster((sources.length ? expected.rows : []).map(row =>
      [row.id, row.owner, row.version_id, row.archive_id, row.decision_id])));
  check(`${phase} HTTP evidence identity, status and date`, roster((card?.sources ?? []).map(sourceRow)), roster(sources));
  check(`${phase} UI evidence identity, status and date`, roster(ui.flatMap((entry) => entry.sources)),
    roster(sources.map(({title, status, date}) => {
      const [year, month, day] = date.split("-");
      return {title, status: statusLabels[status], date: `${year}年${Number(month)}月${Number(day)}日`};
    })));
  return card;
}

function apiRowFromFixture({id, owner, name, degree, title, status, date}) {
  return {id, owner, name, degree, title, status, date};
}

function inspectDrill(phase, card, ui, expected, dates) {
  const spec = card?.applied_query;
  check(`${phase} applied spec`, {
    basis: spec?.basis, operation: spec?.operation, dates: spec?.time_range,
    group: spec?.group_by, subject: spec?.distinct_subject, filters: filters(spec),
  }, {
    basis: "current_effective_archives", operation: "list", dates,
    group: [], subject: "paper_record", filters: ["degree:eq:博士", "publication_status:eq:published"],
  });
  check(`${phase} explicitly requests items`, spec?.include?.includes("items"), true);
  check(`${phase} API full roster count`, card?.pagination?.total, expected.length);
  check(`${phase} API full roster fits on the page`, card?.pagination?.has_more, false);
  check(`${phase} UI card binds to the drill run`, ui?.id, `agent-run-${card?.query_run_id}`);
  check(`${phase} API list matches every archived submission`, roster((card?.items ?? []).map(apiRow)),
    roster(expected.map(apiRowFromFixture)));
  check(`${phase} API publication date matches every row`, roster((card?.items ?? []).map((item) =>
    [item.submission_id, item.publication_date])), roster(expected.map(({id, date}) => [id, date])));
  check(`${phase} UI list matches every archived submission`, roster((ui?.rows ?? []).map(uiRow)),
    roster(expected.map(uiRow)));
  check(`${phase} UI entries retain API order`, (ui?.rows ?? []).map(uiRow),
    (card?.items ?? []).map((item) => uiRow(apiRow(item))));
  check(`${phase} same-title submission identifiers`, sorted((ui?.rows ?? []).map(row => row.submissionId)),
    sorted(expected.map(row => row.id)));
  check(`${phase} in-app row actions`, (ui?.rows ?? []).map(row => row.actions),
    (card?.items ?? []).map(item => [item.student_name, item.title]));
}

async function run() {
  let browser;
  try {
    browser = await chromium.launch({headless: true});
    const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
    const page = await context.newPage();
    page.setDefaultTimeout(30000);
    page.on("console", (message) => {
      if (["error", "warning"].includes(message.type())) observations.console.push({
        type: message.type(), text: message.text(), url: message.location().url,
      });
    });
    page.on("pageerror", (error) => observations.pageErrors.push(error.message));
    page.on("requestfailed", (request) => observations.failedRequests.push({
      url: request.url(), method: request.method(), error: request.failure()?.errorText,
    }));
    page.on("response", (response) => {
      if (response.status() >= 400) observations.httpErrors.push({
        url: response.url(), status: response.status(), method: response.request().method(),
      });
    });
    const screenshot = async (name, panel, showRows = false) => {
      const rows = panel.locator(".teacher-turn").last().locator(".agent-result .paper-item");
      if (showRows && await rows.count() && await rows.last().isVisible()) await rows.last().scrollIntoViewIfNeeded();
      await panel.screenshot({
        path: `${output}/${name}.png`, animations: 'disabled',
      });
      save();
    };
    const liveShot = async (name, target) => {
      if (!liveOutput) return;
      await target.scrollIntoViewIfNeeded();
      await page.screenshot({path: `${liveOutput}/${name}.png`, animations: "disabled"});
    };
    const liveTurnShot = async (name) => {
      if (!liveOutput) return;
      const turn = panel.locator(".teacher-turn").last();
      await liveShot(name, turn.locator('.teacher-view, .teacher-answer').first());
    };

    await page.goto(`${root}/prototype/`);
    check("teacher login role", await login(page, "teacher"), "teacher");
    check("teacher navigation count", await page.getByRole("button", {name: "Agent 论文问答", exact: true}).count(), 0);
    if (process.env.TEST_SUITE === 'rpc') {
      const panel = await openAgent(page);
      const input = panel.getByLabel('你的问题');
      const launch = async question => {
        await input.fill(question);
        await panel.locator('button.send').click();
        await panel.getByRole('button', {name: '停止查询'}).waitFor({timeout: 10000});
      };
      await panel.evaluate(element => {
        window.runtimeFrames = [];
        const observer = new MutationObserver(() => {
          const preview = element.querySelector(".runtime-progress");
          if (!preview) return;
          const frame = {
            phase: preview.querySelector(".runtime-phase")?.textContent,
            length: preview.querySelector(".runtime-text")?.textContent.length ?? 0,
            steps: preview.querySelectorAll(".runtime-steps li").length,
          };
          if (JSON.stringify(frame) !== JSON.stringify(window.runtimeFrames.at(-1))) window.runtimeFrames.push(frame);
        });
        observer.observe(element, {subtree: true, characterData: true, childList: true});
        window.endRuntimeCapture = () => {
          observer.disconnect();
          return window.runtimeFrames;
        };
      });
      const first = responseFor(page, paths.turns, 'POST');
      const extra = '仅统计博士生，给我符合条件的论文记录数。';
      const question = '请按状态日期统计2026年全部归档论文申报记录数。';
      await launch(question + extra);
      check('one composer while generating', await panel.getByRole('textbox').count(), 1);
      check('no steering control', await panel.getByLabel('追加指令').count(), 0);
      const nextQuestion = '继续查一下往年的全部申报情况。';
      await input.fill(nextQuestion);
      await page.screenshot({path: `${output}/running.png`, animations: 'disabled'});
      const draft = panel.locator(".runtime-text").first();
      if (await Promise.race([first.then(() => false), draft.waitFor().then(() => true, () => false)])) {
        await page.screenshot({path: `${output}/streaming.png`, animations: "disabled"});
      }
      const answer = await (await first).json();
      observations.runtimeFrames = await page.evaluate(() => window.endRuntimeCapture());
      const components = turn => turn.messages.flatMap(message => message.createSurface?.components ?? []);
      check("valid final answer", components(answer.turn).length > 0 && !answer.turn.answer_error, true);
      check("completed query in answer", answer.turn?.steps?.some(step => step.status === "completed"), true);
      check('recorded degree request', answer.turn?.user_message.includes(extra), true);
      const narrowed = answer.results?.find(result =>
        result.applied_query.filters.some(f => f.field === 'degree' && f.value === '博士'));
      check('degree filter', Boolean(narrowed), true);
      await panel.locator("button.send").waitFor();
      check('queued draft preserved', await input.inputValue(), nextQuestion);
      check("tool history hidden", await panel.locator(".runtime-steps, [aria-label='执行步骤']").count(), 0);
      check("progress hides tools", observations.runtimeFrames.every(frame => !frame.steps), true);
      await panel.getByText("正在加载查询视图…", {exact: true}).waitFor({state: "hidden"});
      await page.screenshot({path: `${output}/answer.png`, animations: "disabled"});
      const second = responseFor(page, paths.turns, 'POST');
      await launch(nextQuestion);
      await panel.getByRole('button', {name: '停止查询'}).click();
      const cancelled = await second;
      check('stop status', cancelled.status(), 409);
      check('stop code', (await cancelled.json()).code, 'TURN_CANCELLED');
      await panel.locator('button.send').waitFor();
      await page.screenshot({path: `${output}/stopped.png`, animations: 'disabled'});
      const settings = async () => {
        await openMore(panel);
        await panel.getByRole('button', {name:'偏好设置'}).click();
      };
      const full = panel.getByRole('button', {name:'全屏', exact:true});
      const create = panel.getByRole('button', {name:'新对话', exact:true});
      check('toolbar actions share one row', (await full.boundingBox()).y, (await create.boundingBox()).y);
      await openMore(panel);
      await page.screenshot({path: `${output}/more.png`, animations:'disabled'});
      await page.keyboard.press('Escape');
      await full.click();
      check('full viewport', await panel.boundingBox(), {x:0,y:0,...page.viewportSize()});
      await page.screenshot({path: `${output}/fullscreen.png`, animations:'disabled'});
      await panel.getByRole('button', {name:'退出全屏'}).click();
      await openMore(panel);
      await panel.getByRole('button', {name:'偏好设置'}).click();
      await panel.getByLabel('回答详略').waitFor();
      check('deployment engine hidden in preferences', await panel.getByText(/^(Pi|DSH)$/).count(), 0);
      await panel.getByLabel('回答详略').selectOption('brief');
      await panel.getByLabel('呈现方式').selectOption('text');
      await panel.getByText('保存偏好').click();
      await panel.getByText('偏好已保存').waitFor();
      await panel.getByRole('button', {name: '返回对话'}).click();
      await settings();
      await panel.getByLabel('回答详略').waitFor();
      check('preference persisted', await panel.getByLabel('回答详略').inputValue(), 'brief');
      check('view persisted', await panel.getByLabel('呈现方式').inputValue(), 'text');
      await page.screenshot({path: `${output}/settings.png`, animations:'disabled'});
      await openMore(panel);
      await panel.getByRole('button', {name:'运行记录'}).click();
      await panel.locator('.management-row').filter({hasText:'已停止'}).first().waitFor();
      check('cancelled in history', await panel.locator('.management-row').filter({hasText:'已停止'}).count(), 1);
      check('completed in history', await panel.locator('.management-row').filter({hasText:'已完成'}).count(), 1);
      await openMore(panel);
      await panel.getByRole('button', {name:'全部历史记录'}).click();
      await panel.getByLabel('搜索对话').fill('博士生');
      await panel.getByLabel('搜索对话').press('Enter');
      const history = panel.getByRole('region', {name: '全部历史记录'});
      const row = history.locator(`[data-conversation-id="${answer.conversation_id}"]`);
      await row.filter({hasText:'1 轮'}).waitFor();
      await page.screenshot({path: `${output}/management.png`, animations: 'disabled'});
      const title = '博士生归档情况';
      await row.getByText('重命名').click();
      await history.getByLabel('对话标题').fill(title);
      await history.getByRole('button', {name:'保存', exact:true}).click();
      await row.getByText(title).waitFor();
      await row.getByText('归档', {exact:true}).click();
      await row.waitFor({state:'detached'});
      check('archiving deselects the conversation', await panel.locator('.teacher-chat').getAttribute('data-conversation'), '');
      await history.getByRole('button', {name:'已归档', exact:true}).click();
      await row.getByText(title).waitFor();
      await page.screenshot({path: `${output}/archived.png`, animations:'disabled'});
      await row.getByText('恢复', {exact:true}).click();
      await history.getByText('暂无已归档对话').waitFor();
      await history.getByRole('button', {name:'未归档', exact:true}).click();
      await row.getByText(title).waitFor();
      check('restored with new title', await row.getByText(title).count(), 1);
      await settings();
      await panel.getByText('清除偏好').click();
      await panel.getByText('偏好已清除').waitFor();
      check('preferences cleared', await panel.getByLabel('回答详略').inputValue(), '');
      await panel.getByRole('button', {name: '返回对话'}).click();
      await create.click();
      await panel.locator('textarea[aria-label="你的问题"]:enabled:focus').waitFor();
      check('new chat has no prior conversation', await panel.locator('.teacher-chat').getAttribute('data-conversation'), '');
      check('new chat clears draft', await input.inputValue(), '');
      check('new chat clears previous turns', await panel.locator('.teacher-turn').count(), 0);
      await page.screenshot({path: `${output}/new-chat.png`, animations:'disabled'});
      await openMore(panel);
      await panel.locator(`nav [data-conversation-id="${answer.conversation_id}"]`).click();
      await panel.locator('.teacher-turn').first().waitFor();
      check('recent chat restored', await panel.locator('.teacher-chat').getAttribute('data-conversation'), answer.conversation_id);
      await page.setViewportSize({width: 390, height: 844});
      await page.screenshot({path: `${output}/mobile-history.png`, animations:'disabled'});
      await create.click();
      const replies = [];
      for (const question of ["你好，今天有点忙，能陪我聊两句吗？", "我刚结束一场组会，想休息一下。"]) {
        const response = responseFor(page, paths.turns, "POST");
        await input.fill(question);
        await panel.locator("button.send").click();
        const reply = await (await response).json();
        check("ordinary chat has no tools", reply.turn?.run_ids, []);
        const blocks = components(reply.turn);
        check("ordinary chat has no generated panels", blocks.filter(b => b.component !== "Text"), []);
        const publicText = blocks.map(b => b.text).filter(text => text?.trim());
        check("ordinary chat has text", publicText.length > 0, true);
        replies.push(reply.turn.messages);
        await panel.locator(`[data-turn-id="${reply.turn.id}"] .teacher-answer`).waitFor();
        await input.waitFor();
      }
      const answers = panel.locator(".teacher-turn .teacher-answer");
      const rendered = await answers.allTextContents();
      check("two nonempty chat replies", rendered.filter(text => text.trim()).length, 2);
      const reopened = await refresh(page, panel);
      check("original messages preserved", reopened.body.turns.map(turn => turn.messages), replies);
      await panel.locator(".teacher-answer").nth(1).waitFor();
      const messages = await panel.locator(".teacher-turn .bubble.assistant").allTextContents();
      check("both original replies visible after reopening", await answers.allTextContents(), rendered);
      check("plain replies have no tool or source panels",
        await panel.locator(".teacher-turn :is(details, .agent-result, .teacher-visual)").count(), 0);
      check("no repeated assistant headings", messages.some(s => /助手解读|加粗数值来自查询/.test(s)), false);
      await page.screenshot({path: `${output}/chat.png`, animations: "disabled"});
      return;
    }
    if (process.env.TEST_SUITE === 'agent') {
      await page.screenshot({path: `${output}/workspace.png`, animations: 'disabled'});
      const panel = await openAgent(page);
      await require('./agent_browser.cjs')({page, panel, fixture, output, check, observations, save,
        responseFor, paths, selectConversation, revealEvidence, revoke});
      return;
    }
    let panel = await openAgent(page);
    const {dates, clock, overview, doctoral, drill: drillRoster, studentName, namedPapers, published} = fixture;

    const first = await send(page, panel, "今年论文发表情况怎么样？");
    observations.phases.overview = first;
    if (invalidReceipt) {
      check("injected receipt returns planner error", first.body.code, "INVALID_PLANNER_OUTPUT");
      check("no uncaught page errors", observations.pageErrors, []);
      return;
    }
    if (first.status !== 200) return;
    inspectAggregate("annual overview", first, overview, dates, clock);
    const overviewTurn = panel.locator(".teacher-turn").last();
    const overviewVisual = await visualRegion(overviewTurn, first.body);
    check('published group visible', (await overviewVisual.innerText()).includes('已发表'), true);
    check("overview uses everyday teacher language", (await overviewVisual.innerText()).includes("下钻"), false);
    await overviewVisual.scrollIntoViewIfNeeded();
    await page.screenshot({path: `${output}/teacher-chart.png`, animations: "disabled"});
    await liveTurnShot("01-live-turn1-overview");
    if (liveOutput) {
      await panel.getByRole("button", {name: "全屏"}).click();
      await liveTurnShot("01b-live-turn1-wide");
      await panel.getByRole("button", {name: "退出全屏"}).click();
    }
    await screenshot("01-overview", panel, true);

    const followup = await send(page, panel, "只看博士生呢？", Boolean(first.body.turn));
    observations.phases.followup = followup;
    check("follow-up uses same conversation", followup.body.conversation_id, first.body.conversation_id);
    check("follow-up uses previous lock version", followup.request.expected_lock_version, first.body.conversation_lock_version);
    const doctoralCard = inspectAggregate("doctoral follow-up", followup, doctoral, dates, clock);
    await liveTurnShot("02-live-turn2-doctor");
    await screenshot("02-doctoral-followup", panel, true);

    const doctoralVisual = await visualRegion(panel.locator(".teacher-turn").last(), followup.body);
    check("follow-up uses everyday teacher language", (await doctoralVisual.innerText()).includes("下钻"), false);
    const groupButton = doctoralVisual.getByRole("button", {name: /已发表.*(记录数|条)/}).first();
    let drill;
    if (await groupButton.count()) {
      const drillPending = responseFor(page, /\/teacher-agent\/runs\/[^/]+\/drilldown$/, "POST");
      const started = performance.now();
      await groupButton.click();
      const drillResponse = await drillPending;
      check("drill HTTP", drillResponse.status(), 200);
      check("drill targets follow-up card", new URL(drillResponse.url()).pathname,
        `/api/v1/teacher-agent/runs/${doctoralCard?.query_run_id}/drilldown`);
      const updated = panel.locator(".teacher-turn").last().locator(".answer-detail");
      await updated.locator(".teacher-view").first().waitFor();
      check("drill keeps two user questions", await panel.locator(".bubble.user").count(), 2);
      check("drill keeps two replies", await panel.locator(".teacher-turn").count(), 2);
      check("group remains visible", await groupButton.isVisible(), true);
      check("one answer with inline detail", await doctoralVisual.locator(".teacher-answer").count(), 1);
      await revealEvidence(doctoralVisual);
      drill = await capture(drillResponse, panel, started);
      observations.phases.drill = drill;
      check("drill has no extra turn", drill.body.result.turn_id, null);
      check("rendered drill components", await updated.locator("[data-component]").evaluateAll(
        nodes => nodes.map(node => node.dataset.component)), flatten(roots(drill.body.answer)).map(node => node.component));
      inspectDrill("drill", drill.body.result, drill.ui.turns.at(-1)?.cards.find(card => card.id === `agent-run-${drill.body.result.query_run_id}`), drillRoster, dates);
      await screenshot("03-drill", panel, true);
    } else {
      check("doctoral published group has drill button", false, true);
    }

    if (liveOutput) {
      const card = panel.locator(".teacher-turn").last();
      const note = card.locator(".submission-label:visible").first();
      await note.waitFor();
      await liveShot("03-live-turn3-published", note);
      await card.locator(".answer-detail .record-title .record-link").first().click();
      const modal = page.getByRole("heading", {name: "论文成果 · 材料详情", exact: true});
      await modal.waitFor();
      await liveShot("04-live-inapp-modal", modal);
      check("material opens in app", new URL(page.url()).pathname, "/prototype/");
      await page.getByLabel("关闭").click();
      panel = await openAgent(page);
      const portrait = await send(page, panel, `看看${studentName}的成长画像`, true);
      observations.phases.portrait = portrait;
      await revealEvidence(panel.locator(".teacher-turn").last());
      const portraitCard = panel.locator(".teacher-turn").last().locator(".agent-result").first();
      const button = portraitCard.locator(".agent-portrait > p .record-link").first();
      await button.waitFor();
      await liveShot("05-live-turn4-portrait", portraitCard.getByRole("heading", {name: `${studentName}的成长画像`}).first());
      await button.click();
      await page.waitForURL(/#portraits$/);
      check("portrait opens in app", new URL(page.url()).pathname, "/prototype/");
      check("portrait opens the requested student", await page.getByLabel("选择画像学生").inputValue(), fixture.studentId);
      check("no uncaught page errors", observations.pageErrors, []);
      return;
    }

    const conversationId = await panel.locator(".teacher-chat").getAttribute("data-conversation");
    const reloadPending = responseFor(page, paths.detail);
    await page.reload();
    await page.locator(".campus-shell").waitFor();
    panel = await openAgent(page);
    const reloaded = await capture(await reloadPending, panel);
    observations.phases.reload = reloaded;
    check("browser reload detail HTTP", reloaded.status, 200);
    check("browser reload restored conversation", reloaded.body.conversation.id, conversationId);
    check("browser reload restores the two questions", reloaded.body.turns.map((item) => item.turn_index), [1, 2]);
    if (drill) {
      check("browser reload restores original answer", reloaded.body.latest_result?.query_run_id, doctoralCard?.query_run_id);
      check("temporary view closed", await panel.locator(".answer-detail").count(), 0);
      const refreshed = await refresh(page, panel);
      observations.phases.refresh = refreshed;
      check("conversation refresh detail HTTP", refreshed.status, 200);
      check("conversation refresh keeps the same selection", await panel.locator(".teacher-chat").getAttribute("data-conversation"), conversationId);
      check("conversation refresh returns the same conversation", refreshed.body.conversation?.id, conversationId);
      check("conversation refresh restores the two questions", refreshed.body.turns.map((item) => item.turn_index), [1, 2]);
      check("conversation refresh preserves original answer", refreshed.body.latest_result?.query_run_id, doctoralCard?.query_run_id);
      check("temporary view closed", await panel.locator(".answer-detail").count(), 0);
    }
    await screenshot("04-browser-reload", panel, true);

    await selectConversation(page, panel, "");
    const summary = await send(page, panel, "今年论文发表情况怎么样？");
    const listed = await send(page, panel, "已发表的是哪几篇？", true);
    check("publication list follows the overview", listed.body.conversation_id, summary.body.conversation_id);
    observations.phases.publishedList = listed;
    const listedRows = panel.locator(".teacher-turn").last().locator(".agent-result .paper-item");
    check("teacher sees the published titles", sorted(listed.ui.turns.at(-1)?.cards.flatMap(card => card.rows.map(row => row.title)) ?? []),
      sorted(overview.rows.filter(row => row.status === "published").map(row => row.title)));
    if (await listedRows.count()) {
      const listTurn = panel.locator(".teacher-turn").last();
      const listVisual = await visualRegion(listTurn, listed.body);
      const material = listVisual.locator(".paper-title .record-link").first();
      await material.waitFor();
      await material.scrollIntoViewIfNeeded();
      await page.screenshot({path: `${output}/teacher-published-list.png`, animations: "disabled"});
      await material.click();
      await page.getByRole("heading", {name: "论文成果 · 材料详情", exact: true}).waitFor();
      await page.screenshot({path: `${output}/teacher-material.png`, animations: "disabled"});
      await page.getByLabel("关闭").click();
      panel = await openAgent(page);
    }

    await selectConversation(page, panel, "");
    const named = await send(page, panel, `请列出${studentName}已发表的论文。`);
    observations.phases.named = named;
    const namedCard = named.body.result;
    const namedId = named.body.conversation_id;
    const namedAnchor = `agent-run-${namedCard?.query_run_id}`;
    check("named query resolves to one synthetic student ID", filters(namedCard?.applied_query), [
      "publication_status:eq:published", `student_id:eq:${fixture.studentId}`,
    ]);
    check("named API records", sorted((namedCard?.items ?? []).map((item) => item.title)), sorted(namedPapers));
    check("named UI rows", sorted((named.ui.turns.at(-1)?.cards.find(card => card.id === namedAnchor)?.rows ?? []).map((row) =>
      `${row.title}:${row.name}`)), sorted(namedPapers.map((title) => `${title}:${studentName}`)));
    await screenshot("05-named-query", panel, true);
    const namedRows = panel.locator(`#${namedAnchor} .paper-item`);
    await revealEvidence(panel.locator(".teacher-turn").last());
    const firstNamedRow = namedRows.first();
    await firstNamedRow.locator(".paper-title .record-link").click();
    await page.getByRole("heading", {name: "论文成果 · 材料详情", exact: true}).waitFor();
    check("material action stays in app", new URL(page.url()).pathname, "/prototype/");
    check("material action avoids raw API navigation", new URL(page.url()).pathname.includes("/api/"), false);
    await page.getByLabel("关闭").click();
    await firstNamedRow.locator(".paper-student .record-link").click();
    await page.waitForURL(/#portraits$/);
    check("portrait action stays in app", new URL(page.url()).pathname, "/prototype/");
    check("portrait action avoids raw API navigation", new URL(page.url()).pathname.includes("/api/"), false);
    revoke();
    panel = await openAgent(page);
    await panel.getByText("查询范围已变更，本轮内容不可查看。", {exact: true}).waitFor();
    const revoked = await refresh(page, panel);
    observations.phases.namedAfterRevocation = revoked;
    check("revoked named detail HTTP", revoked.status, 200);
    check("named history is revoked", revoked.body.turns.at(-1)?.access_revoked, true);
    check("revoked named detail has no latest cards", revoked.body.latest_results, []);
    check("revoked named UI hides cards", revoked.ui.turns.flatMap((turn) => turn.cards), []);
    check("revoked named UI notice", revoked.ui.turns.at(-1)?.text.includes("查询范围已变更，本轮内容不可查看。"), true);
    check("revoked named UI hides prompt text", revoked.ui.turns.at(-1)?.text.includes(studentName), false);
    if (namedCard?.query_run_id) {
      const reply = await context.request.get(`${root}/api/v1/teacher-agent/runs/${namedCard.query_run_id}`);
      observations.phases.revokedNamedRun = {status: reply.status(), body: await reply.json()};
      check("revoked named run HTTP", reply.status(), 404);
    }
    await screenshot("06-named-revoked", panel);

    const restricted = await selectConversation(page, panel, conversationId);
    observations.phases.aggregateAfterRevocation = restricted;
    check("aggregate conversation detail after revocation HTTP", restricted.status, 200);
    check("aggregate history is restricted", restricted.body.turns.map((turn) => turn.access_revoked),
      restricted.body.turns.map(() => true));
    check("no historical results after revocation", restricted.body.latest_results, []);
    check("no latest result after revocation", restricted.body.latest_result, null);
    check("no historical runs after revocation", restricted.body.turns.flatMap(turn => turn.run_ids), []);
    check("scope-checked UI has no cards", restricted.ui.turns.flatMap(turn => turn.cards), []);
    check("scope-checked UI shows restriction", restricted.ui.turns.at(-1)?.text.includes("查询范围已变更"), true);
    if (doctoralCard?.query_run_id) {
      const reply = await context.request.get(`${root}/api/v1/teacher-agent/runs/${doctoralCard.query_run_id}`);
      const body = await reply.json();
      observations.phases.restrictedGroupRun = {status: reply.status(), body};
      check("aggregate group run after revocation HTTP", reply.status(), 404);
      check("no historical groups", Object.hasOwn(body, "summary"), false);
      check("no historical rows", Object.hasOwn(body, "items"), false);
      check("no historical evidence", Object.hasOwn(body, "sources"), false);
    }
    await screenshot("07-aggregate-restricted", panel);

    await logout(page);
    check("manager login role", await login(page, "manager"), "manager");
    panel = await openAgent(page);
    await openMore(panel);
    check("manager starts without teacher history", await panel.locator("[data-conversation-id]").count(), 0);
    await page.keyboard.press("Escape");
    const manager = await send(page, panel, "请列出今年已发表的论文。");
    observations.phases.manager = manager;
    const managerCard = manager.body.result;
    check("manager applied publication-date range", managerCard?.applied_query?.time_range, {...dates, field: "publication_date"});
    check("manager API visible publications", sorted((managerCard?.items ?? []).map((item) => item.title)), sorted(published));
    check("manager UI visible publications", sorted((manager.ui.turns.at(-1)?.cards[0]?.rows ?? []).map((row) => row.title)),
      sorted(published));
    check("manager has distinct conversation", [conversationId, namedId].includes(manager.body.conversation_id), false);
    await screenshot("08-manager", panel, true);

    await logout(page);
    check("student login role", await login(page, studentLogin), "student");
    const studentAgentRequests = [];
    page.on("request", (request) => {
      const pathname = new URL(request.url()).pathname;
      if (pathname.startsWith("/api/v1/teacher-agent/")) studentAgentRequests.push({method: request.method(), pathname});
    });
    panel = await openAgent(page, false);
    const guide = panel.getByText("使用指引模式 · AI 对话服务暂未接入", {exact: true});
    await guide.waitFor();
    await panel.getByLabel("输入消息").fill("查询我的个人数据");
    await panel.getByRole("button", {name: "发送消息", exact: true}).click();
    const reply = panel.getByText(/无法查询个人数据或执行操作/);
    await reply.waitFor();
    observations.phases.student = {
      guide: await guide.innerText(),
      reply: await reply.innerText(),
      teacherPanelCount: await panel.locator(".teacher-chat").count(),
      teacherNavCount: await page.getByRole("button", {name: "Agent 论文问答", exact: true}).count(),
      agentRequests: studentAgentRequests,
    };
    check("student teacher panel count", observations.phases.student.teacherPanelCount, 0);
    check("student teacher navigation count", observations.phases.student.teacherNavCount, 0);
    check("student guide sends no teacher-agent requests", studentAgentRequests, []);
    check("no uncaught page errors", observations.pageErrors, []);
    await screenshot("09-student-guide", panel);
  } catch (error) {
    observations.harness_error = {name: error.name, message: error.message.replace(/\x1b\[[\d;]*m/g, "")};
    console.error(`${error.name}: ${observations.harness_error.message}`);
    process.exitCode = 2;
  } finally {
    save();
    await browser?.close();
    const failed = observations.checks.filter((item) => !item.pass).length;
    console.log(`${observations.checks.length} browser checks, ${failed} failed`);
    if (failed && !process.exitCode) process.exitCode = 1;
  }
}

run();
