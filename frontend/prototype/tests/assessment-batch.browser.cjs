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
  const page = await browser.newPage({
    viewport: { width, height: 1000 },
  });
  t.after(() => page.close());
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
    await form.getByRole("checkbox", { name: /合成论文甲/ }).check();
  }
  if (paperKind !== "service-only") {
    await form.locator("#add-assessment-paper").click();
    const paper = form.locator("[data-paper]").last();
    await paper
      .locator("[name=title]")
      .fill(paperKind === "flagged" ? "合成论文丙" : "合成论文甲");
    await paper.locator("[name=grade]").selectOption("CCF-A");
    await paper.locator("[name=status]").selectOption("published");
    await paper.locator("[name=role]").selectOption("first");
    await paper
      .locator("[name=affiliation]")
      .selectOption(paperKind === "flagged" ? "unknown" : "ecnu");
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
    `奖学金批量核定跳过异常，学生申诉后重开查看处理结果 (${width}px)`,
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
      assert.match(await normalRow.innerText(), /可批量确认/);
      if (width === 390) {
        await results.getByRole("button", { name: /全选可批量项/ }).click();
      } else {
        await results.getByLabel("全选可批量确认项").check();
      }
      assert.ok(await normalRow.getByRole("checkbox").isChecked());
      await results.locator("[name=note]").fill("按申报内容核定分数");
      await capture(teacher, `${width}-03-selection`);
      const batch = await expectResponse(
        teacher,
        `/assessment-tasks/${task}/confirm-batch`,
        "POST",
        () =>
          results
            .getByRole("button", { name: /批量确认已选\s*（\s*1\s*项\s*）/ })
            .click(),
        200,
      );
      assert.deepEqual(
        batch.items.map((item) => item.submission_id),
        [id],
      );
      assert.equal(batch.items[0].total, 15);
      await openResults(teacher, task);
      assert.match(await normalRow.innerText(), /评分已核定/);
      assert.match(await flaggedRow.innerText(), /未核定/);
      const detail = await openResults(student, task);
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
      const appeal = "请核实班长任职期间的服务加分。";
      const reply = "按学生自报的班长任职计3分，维持核定分数。";
      const endpoint = `/submissions/${id}/assessment/appeal`;
      await detail.locator("[name=reason]").fill(appeal);
      await expectResponse(
        student,
        endpoint,
        "POST",
        () => detail.getByRole("button", { name: /提交申诉/ }).click(),
        200,
      );
      await openResults(teacher, task);
      await normalRow.locator(record(id)).click();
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
        "3",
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
      const reopened = await login(t, "student1", "scholarship");
      await reopened
        .locator(`[data-action="assessment-results:${task}"]`)
        .click();
      const reviewed = reopened.locator("#dialog");
      await reviewed.locator(record(id)).click();
      await reviewed
        .getByRole("heading", { name: /教师核定分 · 15(\.0)? \/ 100$/ })
        .waitFor();
      await reviewed
        .getByText(reply, { exact: false })
        .first()
        .scrollIntoViewIfNeeded();
      await capture(reopened, `${width}-06-resolved`);
    },
  );

for (const width of [1440, 390])
  test(
    `批量核定发生真实版本冲突时保留有效选择、意见和焦点 (${width}px)`,
    { timeout: 120000 },
    async (t) => {
      const task = await publish(await login(t, "manager", "scholarship"));
      const first = await login(t, "student1", "scholarship");
      const second = await login(t, "student2", "scholarship");
      const firstId = await submit(first, task, "班长自报甲", "normal");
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
      const endpoint = `/assessment-tasks/${task}/confirm-batch`;
      await results.getByRole("button", { name: /全选可批量项/ }).click();
      assert.ok(await firstBox.isChecked());
      assert.ok(await secondBox.isChecked());
      await note.fill("按自报项目核定分数，保留本次意见");
      const refresh = results.locator("[data-refresh-results]");
      await refresh.click();
      await teacher.waitForFunction(() =>
        document.activeElement?.matches("[data-refresh-results]"),
      );
      await assertFocused(refresh);
      assert.ok(await firstBox.isChecked());
      assert.ok(await secondBox.isChecked());
      assert.equal(await note.inputValue(), "按自报项目核定分数，保留本次意见");

      const concurrent = await login(t, "teacher", "scholarship");
      const concurrentResults = await openResults(concurrent, task);
      await concurrentResults
        .locator(`[data-batch-item][value="${secondId}"]`)
        .check();
      await concurrentResults
        .locator("#assessment-batch-confirm [name=note]")
        .fill("按自报项目核定分数");
      const otherBatch = await expectResponse(
        concurrent,
        endpoint,
        "POST",
        () => concurrentResults.locator("[data-batch-submit]").click(),
        200,
      );
      assert.deepEqual(
        otherBatch.items.map((item) => item.submission_id),
        [secondId],
      );
      assert.equal(otherBatch.items[0].total, 4);
      await expectResponse(
        teacher,
        endpoint,
        "POST",
        () => batchButton.click(),
        409,
      );
      await results.getByText(/已自动刷新名单并重新校验已选项/).waitFor();
      assert.ok(await firstBox.isChecked());
      assert.equal(await secondBox.count(), 0);
      assert.equal(await note.inputValue(), "按自报项目核定分数，保留本次意见");
      assert.equal(
        await results.locator("[data-batch-count]").innerText(),
        "1",
      );
      await assertFocused(note);
      await capture(teacher, `${width}-07-conflict`);
      const retried = await expectResponse(
        teacher,
        endpoint,
        "POST",
        () => batchButton.click(),
        200,
      );
      assert.deepEqual(
        retried.items.map((item) => item.submission_id),
        [firstId],
      );
      assert.equal(retried.items[0].total, 15);
      await openResults(teacher, task);
      for (const name of ["演示学生一", "演示学生二"]) {
        assert.match(
          await results.locator("tr").filter({ hasText: name }).innerText(),
          /评分已核定/,
        );
      }
      await capture(teacher, `${width}-08-retried`);
    },
  );
