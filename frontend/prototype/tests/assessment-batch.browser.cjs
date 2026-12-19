const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { mkdir, mkdtemp, readdir, rm } = require("node:fs/promises");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { before, after, test } = require("node:test");
const { chromium } = require("playwright");

const backend = path.resolve(__dirname, "../../../backend");

const { tmpdir } = require("node:os");
let build;
const attachment = path.join(__dirname, "assessment-paper.pdf");
let evidence;
let server, browser, origin, credentials;

before(
  async () => {
    const python =
      process.env.INNOGRAD_TEST_PYTHON ||
      path.join(
        backend,
        ".venv",
        process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
      );
    build = await mkdtemp(path.join(tmpdir(), "ig-batch-build-"));
    execFileSync(
      process.execPath,
      [
        require
          .resolve("vite/package.json")
          .replace("package.json", "bin/vite.js"),
        "build",
        "--logLevel",
        "error",
        "--outDir",
        build,
      ],
      { cwd: path.resolve(__dirname, "../..") },
    );
    console.log(
      "Batch build assets",
      (await readdir(path.join(build, "assets"))).sort().join(" "),
    );
    server = spawn(
      python,
      [path.join(__dirname, "assessment_batch_server.py"), build],
      {
        cwd: backend,
        stdio: ["ignore", "pipe", "inherit"],
      },
    );
    const output = createInterface({ input: server.stdout });
    const config = await new Promise((resolve, reject) => {
      output.once("line", (line) => {
        try {
          resolve(JSON.parse(line));
        } catch (error) {
          reject(error);
        }
      });
      server.once("error", reject);
      server.once("exit", (code) =>
        reject(new Error(`测试服务已退出（${code}）`)),
      );
    });
    origin = `http://127.0.0.1:${config.port}`;
    credentials = config.credentials;
    for (let attempt = 0; attempt < 50; attempt++) {
      if (
        await fetch(origin + "/health").then(
          (r) => r.ok,
          () => false,
        )
      )
        break;
      if (attempt === 49) assert.fail("测试服务未就绪");
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    browser = await chromium.launch(
      process.env.PLAYWRIGHT_CHANNEL
        ? { channel: process.env.PLAYWRIGHT_CHANNEL }
        : {},
    );
    evidence =
      process.env.VISUAL_ACCEPTANCE_DIR ||
      (await mkdtemp(path.join(tmpdir(), "ig-assessment-batch-")));
    await mkdir(evidence, { recursive: true });
    console.log("Screenshots", evidence);
  },
  { timeout: 30_000 },
);

after(async () => {
  try {
    await browser?.close();
  } finally {
    if (server?.pid && server.exitCode === null && server.signalCode === null) {
      await new Promise((resolve) => {
        server.once("exit", resolve);
        server.kill();
      });
    }
    if (build) await rm(build, { recursive: true, force: true });
  }
});

async function login(t, username, section, width = 1440) {
  const context = await browser.newContext({
    viewport: { width, height: 1000 },
  });
  t.after(() => context.close());
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(origin + (section ? "/prototype/#" + section : "/"));
  const form = page.locator(section ? "#auth-form" : "#loginForm");
  await form.locator("[name=username]").fill(username);
  await form.locator("input[type=password]").fill(credentials[username]);
  await form.locator("button").click();
  await page.locator(section ? ".campus-masthead" : "#workspace").waitFor();
  page.setDefaultTimeout(5000);
  return page;
}

async function expectResponse(page, endpoint, method, trigger, status) {
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) => r.url().endsWith(endpoint) && r.request().method() === method,
      { timeout: 10_000 },
    ),
    trigger?.(),
  ]);
  assert.equal(response.status(), status, await response.text());
  return response.json();
}

async function capture(page, name) {
  await page.screenshot({ path: path.join(evidence, name + ".png") });
}

async function publish(manager) {
  await manager.locator('[data-action="new-task:scholarship"]').click();
  const form = manager.locator("#modal-form");
  await form.locator("[name=title]").fill("奖学金批量核定回归");
  await form.locator("[name=deadline]").fill("2099-12-31");
  await form.locator("[name=rule_id]").selectOption("scholarship-1");
  await form.getByLabel(/演示学生一/).check();
  await form.getByLabel(/演示学生二/).check();
  await form.locator("[name=period]").fill("2026");
  await form.locator("[name=reference_start]").fill("2026-01-01");
  await form.locator("[name=reference_end]").fill("2026-12-31");
  const task = await expectResponse(
    manager,
    "/cultivation-tasks",
    "POST",
    () => form.locator("button.primary").click(),
    201,
  );
  return task.id;
}

async function submit(student, task, title, paperKind) {
  await student.locator(`[data-action="start-task:${task}"]`).click();
  const form = student.locator("#assessment-edit");
  await form.locator("#assessment-base [name=title]").fill(title);
  await form.locator("[name=summary]").fill("年度奖学金申请。");
  if (paperKind !== "flagged") {
    await form
      .locator("[name=student_service]")
      .fill(
        paperKind === "service-only"
          ? "2026年度担任班长，组织班会。\n参与社区志愿服务。"
          : "2026年度担任班长，组织班会。",
      );
  }
  if (paperKind === "normal") {
    await form.getByRole("checkbox", { name: /合成论文乙/ }).uncheck();
    assert.equal(
      await form.locator("[data-paper] [name=title]").inputValue(),
      "合成论文甲",
    );
  }
  if (paperKind === "flagged") {
    await form.locator("#add-assessment-paper").click();
    const paper = form.locator("[data-paper]").last();
    await paper.locator("[name=title]").fill("合成论文丙");
    await paper.locator("[name=grade]").selectOption("CCF-A");
    await paper.locator("[name=status]").selectOption("published");
    await paper.locator("[name=role]").selectOption("first");
    await paper.locator("[name=affiliation]").selectOption("unknown");
  }
  await form.locator("#assessment-upload").setInputFiles(attachment);
  await form
    .locator("#assessment-files")
    .getByText("assessment-paper.pdf")
    .waitFor();
  const [response] = await Promise.all([
    student.waitForResponse(
      (r) => r.url().endsWith("/submit") && r.request().method() === "POST",
    ),
    form.locator("[value=submit]").click(),
  ]);
  assert.equal(response.status(), 202, await response.text());
  await student.locator("#dialog").waitFor({ state: "hidden" });
  const id = response.url().split("/").at(-2);
  const suggestion = await waitForSuggestion(student, id);
  if (paperKind !== "flagged") {
    assert.equal(suggestion.scores.student_work, 3);
    assert.equal(
      suggestion.scores.social_service,
      paperKind === "normal" ? 0 : 1,
    );
    assert.equal(suggestion.total, paperKind === "normal" ? 15 : 4);
  }
  return id;
}

async function waitForSuggestion(student, id) {
  const endpoint = origin + `/api/v1/submissions/${id}/assessment`;
  for (let attempt = 0; attempt < 100; attempt++) {
    const assessment = await student.request.get(endpoint);
    assert.equal(assessment.status(), 200, await assessment.text());
    const { agent, suggestion } = await assessment.json();
    if (["queued", "running"].includes(agent?.status)) {
      await new Promise((resolve) => setTimeout(resolve, 200));
      continue;
    }
    assert.equal(agent?.status, "succeeded", JSON.stringify(agent));
    assert.equal(agent.mode, "rules");
    assert.deepEqual(agent.parse_warnings, []);
    assert.ok(suggestion);
    return suggestion;
  }
  assert.fail(`规则评审未完成 ${id}`);
}

async function assertFocused(locator) {
  await locator.waitFor();
  assert.ok(
    await locator.evaluate((element) => element === document.activeElement),
  );
}

async function openFromMainSite(t, width, id) {
  const teacher = await login(t, "teacher", null, width);
  await teacher.locator(`#records [data-record-id="${id}"]`).click();
  await teacher.locator("#dialog [data-back-to-results]").waitFor();
  assert.equal(new URL(teacher.url()).pathname, "/prototype/");
  return teacher;
}

async function openResults(page, task) {
  await page.reload();
  await page.locator(`[data-action="assessment-results:${task}"]`).click();
  const dialog = page.locator("#dialog");
  await dialog.locator("tbody tr").first().waitFor();
  return dialog;
}

for (const width of [1440, 390])
  test(
    `奖学金异常与历史申诉处理后按名单快照发布并冻结 (${width}px)`,
    { timeout: 120000 },
    async (t) => {
      const task = await publish(await login(t, "manager", "scholarship"));
      const flagged = await login(t, "student2", "scholarship");
      const student = await login(t, "student1", "scholarship");
      const flaggedId = await submit(flagged, task, "单位待核验", "flagged");
      const id = await submit(student, task, "班长工作申报", "normal");
      const teacher = await openFromMainSite(t, width, flaggedId);
      const results = teacher.locator("#dialog");
      await results.locator("[data-back-to-results]").click();
      const record = (ident) => `[data-action="record:${ident}"]`;
      const normalRow = results.locator("tr").filter({ hasText: "演示学生一" });
      const flaggedRow = results
        .locator("tr")
        .filter({ hasText: "演示学生二" });
      assert.match(await flaggedRow.innerText(), /需单独核定/);
      await assertFocused(flaggedRow.locator(record(flaggedId)));
      const table = results.locator(".assessment-results-table");
      assert.ok(await table.evaluate((el) => el.scrollWidth <= el.clientWidth));
      await capture(teacher, `${width}-01-results`);
      await flaggedRow.locator(record(flaggedId)).click();
      await teacher.locator("#assessment-confirm").waitFor();
      await results
        .getByText(/申报论文与有效归档引用不一致/)
        .first()
        .waitFor();
      await capture(teacher, `${width}-02-exception`);
      await results.locator("[data-back-to-results]").click();
      await assertFocused(flaggedRow.locator(record(flaggedId)));

      assert.equal(
        await flaggedRow.getByRole("checkbox", { disabled: false }).count(),
        0,
      );
      assert.match(await normalRow.innerText(), /待批次发布/);
      const selectAll = async () => {
        if (width === 390) {
          await results.getByRole("button", { name: /全选正常项/ }).click();
        } else {
          await results.getByLabel("全选待发布正常项").check();
        }
      };
      await selectAll();
      const publishButton = results.locator("[data-batch-submit]");
      assert.ok(await publishButton.isDisabled());
      await flaggedRow.locator(record(flaggedId)).click();
      const confirm = results.locator("#assessment-confirm");
      await confirm.locator("[name=note]").fill("已核对申报与归档记录");
      await confirm.locator("[name=confirmed]").check();
      await expectResponse(
        teacher,
        `/submissions/${flaggedId}/assessment`,
        "POST",
        () => confirm.locator("[value=approved]").click(),
        200,
      );
      await confirm.waitFor({ state: "hidden" });

      // Seed an unresolved record from the previous workflow before publication.
      const appeal = "请核实论文归档记录。";
      const reply = "已核对归档记录，维持核定分数。";
      const endpoint = `/submissions/${flaggedId}/assessment/appeal`;
      const { csrf_token } = await (
        await flagged.request.get(origin + "/api/v1/me")
      ).json();
      const { version_id, expected_lock_version } = await (
        await flagged.request.get(
          origin + `/api/v1/submissions/${flaggedId}/assessment`,
        )
      ).json();
      const pending = await flagged.request.post(
        origin + "/api/v1" + endpoint,
        {
          headers: {
            "X-CSRF-Token": csrf_token,
            "Idempotency-Key": `legacy-${flaggedId}`,
          },
          data: { reason: appeal, version_id, expected_lock_version },
        },
      );
      assert.equal(pending.status(), 200, await pending.text());
      await openResults(teacher, task);
      await flaggedRow.locator(record(flaggedId)).click();
      await results.getByText(appeal, { exact: false }).first().waitFor();
      await results
        .locator("#assessment-appeal-resolve")
        .scrollIntoViewIfNeeded();
      await capture(teacher, `${width}-05-appeal`);
      const resolveForm = results.locator("#assessment-appeal-resolve");
      const fields = resolveForm.locator("[data-appeal-score-fields]");
      assert.equal(await fields.isVisible(), false);
      assert.ok(await fields.locator("[name=student_work]").isDisabled());
      await resolveForm.locator("[value=adjust]").check();
      assert.ok(await fields.isVisible());
      assert.equal(
        await fields.locator("[name=student_work]").inputValue(),
        "0",
      );
      await resolveForm.locator("[value=uphold]").check();
      assert.equal(await fields.isVisible(), false);
      assert.ok(await fields.locator("[name=student_work]").isDisabled());
      await resolveForm.locator("[name=note]").fill(reply);
      const confirmation = resolveForm.locator("[name=confirmed]");
      assert.equal(
        await confirmation.evaluate((el) => el.labels[0].textContent.trim()),
        "确认本次申诉处理结果",
      );
      await confirmation.check();
      await confirmation.scrollIntoViewIfNeeded();
      await capture(teacher, `${width}-05-confirmation`);
      await expectResponse(
        teacher,
        endpoint + "/resolve",
        "POST",
        () => resolveForm.getByRole("button", { name: "确认维持原判" }).click(),
        200,
      );
      await resolveForm.waitFor({ state: "hidden" });
      await openResults(teacher, task);
      await selectAll();
      assert.ok(await normalRow.getByRole("checkbox").isChecked());
      await results.locator("[name=note]").fill("已核对全批申报");
      await capture(teacher, `${width}-03-selection`);
      const batch = await expectResponse(
        teacher,
        `/assessment-tasks/${task}/publish`,
        "POST",
        () => publishButton.click(),
        200,
      );
      assert.equal(batch.publication_status, "published");
      await results
        .locator(".assessment-batch-status")
        .getByText(/不可修改/)
        .waitFor();
      assert.match(await normalRow.innerText(), /评分已核定/);
      assert.match(await flaggedRow.innerText(), /评分已核定/);
      const detail = await openResults(student, task);
      assert.equal(
        await student.locator(`[data-action="start-task:${task}"]`).count(),
        0,
      );
      await student
        .locator(`main [data-action="record:${id}"]`)
        .first()
        .waitFor({ state: "attached" });
      await detail.locator(record(id)).click();
      const score = detail.getByRole("heading", {
        name: /教师核定分 · 15(\.0)? \/ 100$/,
      });
      await score.waitFor();
      const serviceScore = detail
        .locator(".assessment-score-table tr")
        .filter({ has: student.getByText("学生工作", { exact: true }) });
      assert.equal(
        await serviceScore.first().locator("td").nth(1).innerText(),
        "3",
      );
      assert.match(await serviceScore.first().innerText(), /按学生自报计分/);
      await serviceScore.first().scrollIntoViewIfNeeded();
      await capture(student, `${width}-04-confirmed`);
      assert.equal(
        await detail
          .locator("#assessment-appeal-form, [data-assessment-correct]")
          .count(),
        0,
      );
      const reopened = await login(t, "student2", "scholarship");
      const reviewed = await openResults(reopened, task);
      await reviewed.locator(record(flaggedId)).click();
      await reviewed
        .getByText(reply, { exact: false })
        .first()
        .scrollIntoViewIfNeeded();
      await capture(reopened, `${width}-06-resolved`);
    },
  );

for (const width of [1440, 390])
  test(
    `同一浏览器多标签页发布时旧快照返回 409，刷新并重新核对后发布 (${width}px)`,
    { timeout: 120000 },
    async (t) => {
      const task = await publish(await login(t, "manager", "scholarship"));
      const first = await login(t, "student1", "scholarship");
      const second = await login(t, "student2", "scholarship");
      const firstId = await submit(first, task, "班长自报甲", "normal");
      const early = await login(t, "teacher", "scholarship", width);
      await early.locator(`[data-action="assessment-results:${task}"]`).click();
      await early.getByText(/还有 1 人未提交/).waitFor();
      await early.locator("[data-batch-item]").check();
      assert.ok(await early.locator("[data-batch-submit]").isDisabled());
      await early.close();
      const secondId = await submit(second, task, "班长自报乙", "service-only");
      const teacher = await openFromMainSite(t, width, firstId);
      const results = teacher.locator("#dialog");
      await results.locator("[data-back-to-results]").click();
      const firstBox = results.locator(`[data-batch-item][value="${firstId}"]`);
      const secondBox = results.locator(
        `[data-batch-item][value="${secondId}"]`,
      );
      const note = results.locator("#assessment-batch-confirm [name=note]");
      const batchButton = results.locator("[data-batch-submit]");
      const base = `/assessment-tasks/${task}`;
      await results.getByRole("button", { name: /全选正常项/ }).click();
      await note.fill("核对更正后的申报");
      const original = await expectResponse(
        teacher,
        base + "/results",
        "GET",
        () => results.locator("[data-refresh-results]").click(),
        200,
      );
      await results.locator("[data-refresh-results]:focus").waitFor();
      assert.ok(original.publication_snapshot);
      assert.ok(await firstBox.isChecked());
      assert.ok(await secondBox.isChecked());

      await second.locator(`[data-action="start-task:${task}"]`).click();
      const correct = second.locator("[data-assessment-correct]");
      const correctionPath = `/submissions/${secondId}/assessment/correct`;
      let corrections = 0;
      second.on("request", (request) => {
        if (request.url().endsWith(correctionPath)) corrections++;
      });
      const cancel = second.waitForEvent("dialog").then(async (dialog) => {
        const message = dialog.message();
        await dialog.dismiss();
        assert.match(message, /本批次成绩.*暂停发布/);
        assert.match(message, /重新提交/);
      });
      await Promise.all([cancel, correct.click()]);
      assert.equal(corrections, 0);
      assert.ok(await correct.isEnabled());
      const unchanged = await teacher.request.get(
        origin + "/api/v1" + base + "/results",
      );
      assert.equal(
        (await unchanged.json()).publication_snapshot,
        original.publication_snapshot,
      );
      second.once("dialog", (dialog) => dialog.accept());
      await expectResponse(
        second,
        correctionPath,
        "POST",
        () => correct.click(),
        200,
      );
      assert.equal(corrections, 1);
      const edit = second.locator("#assessment-edit");
      await edit
        .locator("[name=student_service]")
        .fill("2026年度担任班长，组织班会。");
      await edit.locator("[data-ref-refresh]:enabled").waitFor();
      await expectResponse(
        second,
        `/submissions/${secondId}/submit`,
        "POST",
        () => edit.locator("[value=submit]").click(),
        202,
      );
      assert.equal((await waitForSuggestion(second, secondId)).total, 3);

      // A second tab shares the teacher’s cookies but has reviewed a newer list.
      const concurrent = await teacher.context().newPage();
      await concurrent.goto(origin + "/prototype/#scholarship");
      const latest = await expectResponse(
        concurrent,
        base + "/results",
        "GET",
        () =>
          concurrent
            .locator(`[data-action="assessment-results:${task}"]`)
            .click(),
        200,
      );
      assert.ok(latest.publication_snapshot);
      assert.notEqual(
        latest.publication_snapshot,
        original.publication_snapshot,
      );
      await concurrent.close();

      const publishSnapshot = async (snapshot, status) => {
        const [response] = await Promise.all([
          teacher.waitForResponse(
            (r) =>
              r.url().endsWith(base + "/publish") &&
              r.request().method() === "POST",
          ),
          batchButton.click(),
        ]);
        assert.deepEqual(response.request().postDataJSON(), {
          publication_snapshot: snapshot,
          publish_note: "核对更正后的申报",
        });
        assert.equal(response.status(), status, await response.text());
      };
      const refreshed = await expectResponse(
        teacher,
        base + "/results",
        "GET",
        () => publishSnapshot(original.publication_snapshot, 409),
        200,
      );
      assert.equal(refreshed.publication_snapshot, latest.publication_snapshot);
      await results.getByText(/已自动刷新名单并重新校验已选项/).waitFor();
      assert.ok(await firstBox.isChecked());
      assert.equal(await secondBox.isChecked(), false);
      assert.ok(await batchButton.isDisabled());
      assert.equal(await note.inputValue(), "核对更正后的申报");
      await assertFocused(note);
      await capture(teacher, `${width}-07-conflict`);
      await secondBox.check();
      await publishSnapshot(refreshed.publication_snapshot, 200);
      await results
        .locator(".assessment-batch-status")
        .getByText(/不可修改/)
        .waitFor();
      const final = await (
        await teacher.request.get(origin + "/api/v1" + base + "/results")
      ).json();
      assert.equal(final.publication_status, "published");
      assert.equal(
        final.rows.find((row) => row.submission_id === firstId).total,
        15,
      );
      assert.equal(
        final.rows.find((row) => row.submission_id === secondId).total,
        3,
      );
      await capture(teacher, `${width}-08-retried`);
    },
  );
