const { openSidebarPage } = require("./open-sidebar-page.cjs");
const { before, after, test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { spawn } = require("node:child_process");
const { chromium } = require("playwright");
let server, browser, origin, credentials;
const contexts = [];
before(async () => {
  const backend = path.resolve(__dirname, "../../../backend");
  const python =
    process.env.INNOGRAD_TEST_PYTHON ||
    path.join(
      backend,
      ".venv",
      process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
    );
  const fixture = path.join(__dirname, "task_references_server.py");
  const build = path.resolve(__dirname, "../../dist");
  server = spawn(python, [fixture, build], {
    cwd: backend,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stderr = "";
  server.stderr.on("data", (d) => {
    stderr += d.toString();
  });
  const config = await new Promise((resolve, reject) => {
    let buffer = "";
    const timeout = setTimeout(
      () => reject(new Error("Fixture startup timeout: " + stderr)),
      30000,
    );
    server.once("error", reject);
    server.once("exit", (code) => {
      clearTimeout(timeout);
      reject(new Error("Fixture exited " + code + ": " + stderr));
    });
    server.stdout.on("data", (d) => {
      buffer += d.toString();
      const line = buffer.split("\n").find((x) => x.startsWith('{"port"'));
      if (line) {
        clearTimeout(timeout);
        resolve(JSON.parse(line));
      }
    });
  });
  credentials = config.credentials;
  origin = "http://127.0.0.1:" + config.port;
  let ready = false;
  for (let i = 0; i < 50 && !ready; i++) {
    try {
      const response = await fetch(origin + "/health");
      ready = response.ok && (await response.json()).status === "ok";
    } catch {}
    if (!ready) await new Promise((r) => setTimeout(r, 100));
  }
  assert.ok(
    ready,
    "Assessment fixture did not pass its health check: " + stderr,
  );
  browser = await chromium.launch(
    process.env.PLAYWRIGHT_CHANNEL
      ? { channel: process.env.PLAYWRIGHT_CHANNEL }
      : {},
  );
});
after(async () => {
  await browser?.close();
  server?.kill();
});

async function login(username) {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
  });
  contexts.push(context);
  const page = await context.newPage();
  page.errors = [];
  page.on("pageerror", (err) => page.errors.push(err.message));
  await page.goto(origin + "/prototype/#scholarship");
  await page.locator("#auth-form [name=username]").fill(username);
  await page.locator("#auth-form [name=password]").fill(credentials[username]);
  await page.locator("#auth-form button").click();
  await page.locator(".campus-masthead").waitFor();
  return page;
}

async function createTask(page, kind, reviewDeadline) {
  await page.goto(origin + "/prototype/#" + kind);
  await page.locator(`[data-action="new-task:${kind}"]`).click();
  const form = page.locator("#modal-form");
  await form
    .locator("[name=title]")
    .fill(kind === "scholarship" ? "合成奖学金评审" : "合成中期考核");
  await form.locator("[name=deadline]").fill("2099-12-31");
  const rule = form.locator("[name=rule_id]");
  await rule.selectOption(kind + "-1");
  const cutoff = form.getByLabel(/核对截止时间.*北京时间/);
  if (reviewDeadline) {
    await cutoff.fill(reviewDeadline);
    await rule.selectOption("annual-1");
    assert.equal(await cutoff.isVisible(), false);
    await rule.selectOption(kind + "-1");
    assert.equal(await cutoff.inputValue(), reviewDeadline);
  }
  await form.getByLabel(/演示学生一/).check();
  await form.locator("[name=period]").fill("2026");
  if (kind === "scholarship") {
    await form.locator("[name=reference_start]").fill("2026-01-01");
    await form.locator("[name=reference_end]").fill("2026-12-31");
  }
  const response = page.waitForResponse(
    (r) =>
      r.url().endsWith("/cultivation-tasks") && r.request().method() === "POST",
  );
  await form.locator("button.primary").click();
  const res = await response;
  assert.equal(res.status(), 201, await res.text());
  const payload = res.request().postDataJSON();
  assert.equal(
    payload.review_deadline,
    reviewDeadline ? reviewDeadline + "+08:00" : undefined,
  );
  await page.locator("#dialog").waitFor({ state: "hidden" });
  return (await res.json()).id;
}

async function studentForTask(manager, taskId) {
  const res = await manager.request.get(origin + "/api/v1/me/tasks");
  const task = (await res.json()).find((t) => t.id === taskId);
  const students = await (
    await manager.request.get(origin + "/api/v1/students")
  ).json();
  return students.find((s) => s.id === task.student_ids[0]).number;
}

for (const width of [1440, 390]) {
  test(`评审核对截止时间按北京时间创建、补设及更新（${width}px）`, async () => {
    const manager = await login("manager");
    const teacher = await login("teacher");
    for (const page of [manager, teacher]) {
      await page.setViewportSize({ width, height: 850 });
    }
    for (const kind of ["scholarship", "midterm"]) {
      const initial = kind === "scholarship" ? "2100-01-02T12:30" : undefined;
      const task = await createTask(manager, kind, initial);
      await teacher.goto(origin + "/prototype/#" + kind);
      await teacher.reload();
      const open = teacher.locator(
        `[data-action="assessment-results:${task}"]`,
      );
      await open.click();
      const form = teacher.locator("#assessment-review-deadline");
      const field = form.getByLabel(/核对截止时间.*北京时间/);
      assert.equal(await field.inputValue(), initial ?? "");
      assert.ok(await form.evaluate((el) => el.scrollWidth <= el.clientWidth));
      await field.fill("2099-12-31T12:00");
      const save = form.getByRole("button", { name: "保存核对时间" });
      await save.click();
      await form.getByText(/不能早于提交截止时间/).waitFor();
      await field.fill("2100-01-03T09:15");
      const updated = teacher.waitForResponse(
        (r) =>
          r.url().endsWith("/assessment-tasks/" + task) &&
          r.request().method() === "PATCH",
      );
      await save.click();
      const response = await updated;
      assert.equal(response.status(), 200, await response.text());
      assert.equal(
        (await response.json()).review_deadline,
        "2100-01-03T01:15:00+00:00",
      );
      await teacher.reload();
      await open.click();
      assert.equal(await field.inputValue(), "2100-01-03T09:15");
      await teacher.locator("#dialog [data-close]").click();
    }
    for (const page of [manager, teacher]) assert.deepEqual(page.errors, []);
  });
}

test("奖学金按归档填表，刷新和重开草稿保留修改与排除项", async () => {
  const manager = await login("manager");
  const task = await createTask(manager, "scholarship");
  const student = await login(await studentForTask(manager, task));
  const examples = [
    [
      "competition",
      "校赛",
      {
        name: "校赛",
        award: "second",
        role: "leader",
        level: "school",
        team_size: 4,
      },
    ],
    ["patent", "仅申请", { patent_status: "applied" }],
    ["patent", "初审专利", { patent_status: "preliminary" }],
    ["patent", "公开专利", { patent_status: "published" }],
    ["patent", "授权专利", { patent_status: "granted" }],
    ["software_copyright", "已登记软著", { registered: true }],
    ["software_copyright", "待登记软著", { registered: false }],
  ].map(([kind, title, prefill], index) => ({
    kind,
    title,
    prefill,
    submission_id: "example-" + index,
    version_number: 1,
  }));
  await student.route("**/reference-options", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    const partial = data.eligible.find((row) => row.title === "合成论文甲");
    partial.prefill = {
      title: partial.title,
      venue: "合成期刊",
      role: "cofirst",
    };
    data.eligible.push(...examples);
    data.selected_ids.push(...examples.map((row) => row.submission_id));
    await route.fulfill({ response, json: data });
  });
  const form = student.locator("#assessment-edit");
  const checkbox = (name) => form.getByRole("checkbox", { name });
  const open = async () => {
    await student.reload();
    await student.locator(`[data-action="start-task:${task}"]`).click();
    await checkbox(/合成论文甲/).waitFor();
  };
  await open();
  await form.locator("#assessment-base [name=title]").fill("归档复用测试草稿");
  await checkbox(/合成论文乙/).uncheck();
  const paper = form.locator("[data-paper]");
  assert.equal(await paper.count(), 1);
  for (const width of [390, 1440]) {
    await student.setViewportSize({ width, height: 900 });
    assert.ok(await form.evaluate((el) => el.scrollWidth <= el.clientWidth));
    if (process.env.VISUAL_ACCEPTANCE_DIR) {
      fs.mkdirSync(process.env.VISUAL_ACCEPTANCE_DIR, { recursive: true });
      await paper.scrollIntoViewIfNeeded();
      await student.screenshot({
        path: path.join(
          process.env.VISUAL_ACCEPTANCE_DIR,
          `scholarship-prefill-${width}.png`,
        ),
      });
    }
  }
  for (const name of ["grade", "paper_type", "cofirst_count"]) {
    const field = paper.locator(`[name=${name}]`);
    assert.equal(await field.inputValue(), "");
    assert.ok(await field.evaluate((el) => el.validity.valueMissing));
  }
  await paper.locator("[name=grade]").selectOption("CCF-B");
  await paper.locator("[name=venue]").fill("学生补充期刊");
  const competition = form.locator("[data-competition]");
  assert.equal(await competition.locator("[name=team_size]").inputValue(), "4");
  assert.equal(
    await competition.locator("[name=award]").inputValue(),
    "second",
  );
  const preliminary = form.locator("[name=patent_preliminary]");
  const software = form.locator("[name=software_count]");
  assert.equal(await preliminary.inputValue(), "3");
  assert.equal(
    await form.locator("[name=patent_application_only]").inputValue(),
    "1",
  );
  assert.equal(await software.inputValue(), "1");
  await checkbox(/公开专利/).uncheck();
  assert.equal(await preliminary.inputValue(), "2");
  await checkbox(/公开专利/).check();
  await software.fill("5");
  await form.getByRole("button", { name: "刷新匹配" }).click();
  await form.getByText(/已刷新匹配/).waitFor();
  assert.equal(await software.inputValue(), "5");
  assert.equal(await competition.count(), 1);
  assert.equal(await paper.count(), 1);
  await form.getByRole("button", { name: "保存草稿" }).click();
  await form.waitFor({ state: "hidden" });
  await open();
  assert.equal(await paper.count(), 1);
  assert.equal(await paper.locator("[name=grade]").inputValue(), "CCF-B");
  assert.equal(
    await paper.locator("[name=venue]").inputValue(),
    "学生补充期刊",
  );
  assert.equal(await checkbox(/合成论文乙/).isChecked(), false);
  await checkbox(/合成论文甲/).uncheck();
  assert.equal(
    await paper.locator("[name=venue]").inputValue(),
    "学生补充期刊",
  );
  await checkbox(/合成论文甲/).check();
  assert.equal(await paper.count(), 1);
  await checkbox(/已登记软著/).uncheck();
  assert.equal(await software.inputValue(), "5");
  await checkbox(/校赛/).uncheck();
  assert.equal(await competition.count(), 0);
  await checkbox(/校赛/).check();
  await competition.getByRole("button", { name: "移除此竞赛" }).click();
  assert.equal(await checkbox(/校赛/).isChecked(), false);
  assert.equal(await competition.count(), 0);
  assert.deepEqual(student.errors, []);
});

test(
  "real student/teacher/manager scholarship and midterm lifecycle",
  { timeout: 120000 },
  async () => {
    const manager = await login("manager");
    const scholarship = await createTask(manager, "scholarship");
    const midterm = await createTask(manager, "midterm");
    const student = await login(await studentForTask(manager, scholarship));
    const teacher = await login("teacher");
    for (const [task, kind] of [
      [scholarship, "scholarship"],
      [midterm, "midterm"],
    ]) {
      await student.goto(origin + "/prototype/#" + kind);
      await student.reload();
      await student.locator('[data-action="start-task:' + task + '"]').click();
      await student.locator("#assessment-edit").waitFor();
      await student
        .locator("#assessment-base [name=summary]")
        .fill("合成测试：完成智能教育算法设计、实现系统并验证实验。");
      if (kind === "midterm") {
        await student
          .locator("#assessment-base [name=grade_stage]")
          .fill("博士二年级");
        await student
          .locator("#assessment-base [name=plan]")
          .fill("完成对照实验与论文投稿");
        await student.getByRole("checkbox", { name: /合成论文乙/ }).uncheck();
        assert.equal(
          await student.locator("#assessment-base [name=summary]").inputValue(),
          "合成测试：完成智能教育算法设计、实现系统并验证实验。",
        );
        assert.equal(
          await student.locator("#assessment-base [name=plan]").inputValue(),
          "完成对照实验与论文投稿",
        );
      } else {
        const references = student.locator("#assessment-references");
        const selectedPaper = references.getByRole("checkbox", {
          name: /合成论文甲/,
        });
        await selectedPaper.waitFor();
        assert.ok(await selectedPaper.isChecked());
        await references
          .getByRole("checkbox", { name: /合成论文乙/ })
          .uncheck();
        const autoPaper = student.locator("[data-paper]");
        assert.equal(await autoPaper.count(), 1);
        assert.equal(
          await autoPaper.locator("[name=title]").inputValue(),
          "合成论文甲",
        );
        assert.equal(
          await autoPaper.locator("[name=venue]").inputValue(),
          "合成期刊",
        );
        assert.equal(
          await autoPaper.locator("[name=grade]").inputValue(),
          "CCF-A",
        );
        assert.equal(
          await autoPaper.locator("[name=role]").inputValue(),
          "first",
        );
        for (const title of ["合成论文乙", "往年论文"]) {
          await student.locator("#add-assessment-paper").click();
          const paper = student.locator("[data-paper]").last();
          await paper.locator("[name=title]").fill(title);
          await paper.locator("[name=grade]").selectOption("CCF-A");
          await paper.locator("[name=status]").selectOption("published");
          await paper.locator("[name=role]").selectOption("first");
          await paper.locator("[name=affiliation]").selectOption("ecnu");
        }
      }
      await student.locator("#assessment-upload").setInputFiles({
        name: "synthetic.pdf",
        mimeType: "application/pdf",
        buffer: Buffer.from("%PDF-1.7 synthetic browser fixture"),
      });
      await student
        .locator("#assessment-files")
        .getByText("synthetic.pdf")
        .waitFor();
      const submitted = student.waitForResponse(
        (r) => r.url().endsWith("/submit") && r.request().method() === "POST",
      );
      await student.locator("#assessment-edit [value=submit]").click();
      const submissionResponse = await submitted;
      assert.equal(
        submissionResponse.status(),
        202,
        await submissionResponse.text(),
      );
      await student.locator("#dialog").waitFor({ state: "hidden" });
      const assessmentUrl = submissionResponse
        .url()
        .replace(/\/submit$/, "/assessment");
      let progressReads = 0;
      await teacher.route(assessmentUrl, async (route) => {
        const response = await route.fetch();
        const body = await response.json();
        progressReads++;
        body.agent = {
          ...body.agent,
          mode: "chat",
          model: "Synthetic model",
          status: progressReads === 1 ? "running" : "failed",
          progress: { stage: "generating" },
          assessment_error: progressReads === 1 ? null : "合成测试模型超时",
        };
        await route.fulfill({ response, json: body });
      });
      const submissionId = assessmentUrl.split("/").at(-2);
      if (kind === "midterm") {
        await student.route(
          assessmentUrl,
          async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            body.agent = {
              ...body.agent,
              status: "failed",
              assessment_error: "合成测试模型超时",
            };
            await route.fulfill({ response, json: body });
          },
          { times: 1 },
        );
        await student.reload();
        await student.locator(`[data-action="start-task:${task}"]`).click();
        const retry = student.waitForResponse(
          (r) =>
            r.url().endsWith(`/submissions/${submissionId}/ai-jobs`) &&
            r.request().method() === "POST",
        );
        await student
          .getByRole("button", { name: "启动 / 重试模型辅助审核" })
          .click();
        const retried = await retry;
        assert.equal(retried.status(), 202);
        assert.equal(
          retried.request().postDataJSON().version_id,
          (await submissionResponse.json()).version_id,
        );
        await student.locator("#dialog [data-close]").first().click();
      }
      const requests = [];
      const track = (request) => requests.push(new URL(request.url()).pathname);
      teacher.on("request", track);
      await teacher.locator('.nav[data-page="dashboard"]').click();
      const row = teacher.locator(
        `.dashboard-grid tr:has([data-action="record:${submissionId}"])`,
      );
      assert.match(
        await row.innerText(),
        kind === "scholarship" ? /奖学金申报/ : /中期考核/,
      );
      await row.getByRole("button").click();
      await teacher.locator("#assessment-confirm").waitFor();
      teacher.off("request", track);
      assert.ok(requests.includes("/api/v1/workbench/summary"));
      assert.ok(!requests.includes("/api/v1/submissions"));
      await teacher.locator("#assessment-confirm").waitFor();
      await teacher
        .locator("#assessment-confirm [name=note]")
        .fill("正在填写的核定意见");
      await teacher
        .locator("#assessment-progress")
        .getByText(/合成测试模型超时/)
        .waitFor();
      assert.equal(
        await teacher.locator("#assessment-confirm [name=note]").inputValue(),
        "正在填写的核定意见",
      );
      assert.ok(progressReads >= 2);
      await teacher.unroute(assessmentUrl);
      if (kind === "scholarship") {
        assert.equal(
          await teacher
            .locator("#assessment-confirm [name=papers]")
            .inputValue(),
          "12",
        );
        const details = teacher.locator("#dialog tr").filter({
          hasText: /合成论文甲|合成论文乙|往年论文/,
        });
        assert.deepEqual(
          await details
            .locator("td:first-child, td:nth-child(2)")
            .allTextContents(),
          ["合成论文甲", "12"],
        );
      } else {
        assert.equal(
          await teacher.locator("[data-score-dimension]").count(),
          8,
        );
        for (const item of await teacher
          .locator("[data-score-dimension]")
          .all()) {
          await item.locator("[name=information]").fill("35");
          await item.locator("[name=target]").fill("50");
          await item
            .locator("[name=basis]")
            .fill("教师对照合成报告的分项核验依据");
        }
      }
      await teacher
        .locator("#assessment-confirm [name=note]")
        .fill("合成浏览器测试，已核对原件并确认分数");
      await teacher.locator("#assessment-confirm [name=confirmed]").check();
      const assessed = teacher.waitForResponse(
        (r) =>
          r.url().endsWith("/assessment") && r.request().method() === "POST",
      );
      await teacher.locator("#assessment-confirm [value=approved]").click();
      const result = await assessed;
      assert.equal(result.status(), 200, await result.text());
      const body = await result.json();
      assert.equal(
        body.conclusion,
        kind === "scholarship" ? "scored" : "passed",
      );
      await teacher.locator("#assessment-confirm").waitFor({ state: "hidden" });
      if (process.env.VISUAL_ACCEPTANCE_DIR) {
        fs.mkdirSync(process.env.VISUAL_ACCEPTANCE_DIR, { recursive: true });
        await teacher.screenshot({
          path: path.join(
            process.env.VISUAL_ACCEPTANCE_DIR,
            kind + "-teacher.png",
          ),
          fullPage: true,
        });
      }
      await teacher.locator("#dialog [data-close]").first().click();
      await openSidebarPage(teacher, kind);
      await teacher
        .locator(`[data-action="assessment-results:${task}"]`)
        .click();
      if (kind === "midterm") {
        const publish = teacher.locator("[data-batch-submit]");
        const reviewDeadline = teacher.locator(
          "#dialog [name=review_deadline]",
        );
        await reviewDeadline.fill("2100-01-04T09:30");
        assert.ok(await publish.isDisabled());
        await reviewDeadline.fill("");
        await publish.click();
        await teacher
          .locator(".assessment-batch-status")
          .getByText(/不可修改/)
          .waitFor();
        for (const width of [1440, 390]) {
          await teacher.setViewportSize({ width, height: 850 });
          await teacher.locator("#dialog [data-close]").first().click();
          await teacher
            .locator(`[data-action="assessment-results:${task}"]`)
            .click();
          await teacher
            .locator(".assessment-batch-status")
            .getByText(/不可修改/)
            .waitFor();
          assert.equal(await reviewDeadline.count(), 0);
        }
      }
      await teacher
        .locator(`#dialog [data-score-basis="${submissionId}"]`)
        .click();
      await teacher
        .locator("#dialog")
        .getByRole("heading", { name: /教师核定分/ })
        .waitFor();
      await teacher.locator("#dialog [data-close]").first().click();
      const exported = await manager.request.get(
        origin + "/api/v1/assessment-tasks/" + task + "/export",
      );
      assert.equal(exported.status(), 200);
      assert.match(await exported.text(), /总分100/);
      await student.reload();
      await student
        .locator('[data-action="assessment-results:' + task + '"]')
        .click();
      await student.locator('#dialog [data-action^="record:"]').click();
      await student
        .locator("#dialog")
        .getByRole("heading", { name: /教师核定分/ })
        .waitFor();
      assert.equal(await student.locator("#assessment-confirm").count(), 0);
      const detail = student.locator("#dialog");
      for (const width of [1440, 390]) {
        await student.setViewportSize({ width, height: 850 });
        assert.equal(
          await student.locator("#innograd-agent, #agent-panel").count(),
          0,
        );
        assert.equal(await detail.locator("[data-assessment-ask]").count(), 0);
        assert.doesNotMatch(await detail.innerText(), /评分说明|询问 Agent/);
        const basis = detail.locator(".assessment-basis");
        await basis.locator(".assessment-score-table").first().waitFor();
        await basis.getByRole("link", { name: "synthetic.pdf" }).waitFor();
        assert.match(
          await detail.locator(".assessment-student-score").innerText(),
          /\d+ \/ 100/,
        );
        assert.match(
          await detail.locator("#assessment-progress").innerText(),
          kind === "scholarship" ? /核对|核定/ : /不可修改/,
        );
      }
      await student.locator("#dialog [data-close]").first().click();
      await student.setViewportSize({ width: 1440, height: 1000 });
      await student.goto(origin + "/console.html");
      const record = await (
        await student.request.get(
          origin + "/api/v1/submissions/" + submissionId,
        )
      ).json();
      const { form, references } = record.versions.at(-1).snapshot;
      assert.deepEqual(
        references.map((ref) => ref.form.title),
        ["合成论文甲"],
      );
      await student
        .locator("#records button")
        .filter({ hasText: form.title })
        .click();
      await student
        .locator("#dialog")
        .getByRole("heading", { name: /教师核定分/ })
        .waitFor();
      assert.equal(new URL(student.url()).hash, "#" + kind);
      await student.locator("#dialog [data-close]").first().click();
    }
    for (const page of [manager, student, teacher])
      assert.deepEqual(page.errors, []);
  },
);
