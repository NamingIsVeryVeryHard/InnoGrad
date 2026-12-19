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

async function createTask(page, kind) {
  await page.goto(origin + "/prototype/#" + kind);
  await page.locator(`[data-action="new-task:${kind}"]`).click();
  const form = page.locator("#modal-form");
  await form
    .locator("[name=title]")
    .fill(kind === "scholarship" ? "合成奖学金评审" : "合成中期考核");
  await form.locator("[name=deadline]").fill("2099-12-31");
  await form.locator("[name=rule_id]").selectOption(kind + "-1");
  await form.getByLabel(/演示学生一/).check();
  if (kind === "scholarship") {
    await form.locator("[name=period]").fill("2026");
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
      } else {
        const references = student.locator("#assessment-references");
        await references.getByRole("checkbox", { name: /合成论文甲/ }).check();
        await references
          .getByRole("checkbox", { name: /合成论文乙/ })
          .uncheck();
        for (const title of ["合成论文甲", "合成论文乙", "往年论文"]) {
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
      await teacher
        .locator(`#dialog [data-action="record:${submissionId}"]`)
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
      await student.locator("#dialog [data-close]").first().click();
      await student.goto(origin + "/");
      const record = await (
        await student.request.get(
          origin + "/api/v1/submissions/" + submissionId,
        )
      ).json();
      const title = record.versions.at(-1).snapshot.form.title;
      await student
        .locator("#records button")
        .filter({ hasText: title })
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
