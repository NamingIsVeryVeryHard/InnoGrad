const { openSidebarPage } = require("./open-sidebar-page.cjs");
const assert = require("node:assert/strict");
const { execFileSync, spawn } = require("node:child_process");
const { once } = require("node:events");
const { mkdir, readFile, writeFile } = require("node:fs/promises");
const { createServer } = require("node:http");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { setTimeout: delay } = require("node:timers/promises");
const { test } = require("node:test");
const { chromium, expect } = require("playwright/test");

const backend = path.resolve(__dirname, "../../../backend");
const python =
  process.env.INNOGRAD_TEST_PYTHON || path.join(backend, ".venv/bin/python");
const liveDir = process.env.UAT_DATA_DIR;
const opinion =
  "请在下一阶段计划里补上 2027 年 3 月数据核查节点，原认定继续有效。";
const initialPlan = "下一阶段核对实验数据。";
const changedPlan = "2027 年 3 月完成原始数据核查并记录偏差。";
const summary =
  "本年度申报题为 River Study 的论文，稿件编号 SYN-RIVER-029，投稿日期为 2026-10-04。附件为该稿件的投稿通知书。";

async function service(t) {
  if (liveDir) {
    const { url: origin, model } = JSON.parse(
      await readFile(path.join(liveDir, "services.json"), "utf8"),
    );
    const accounts = await readFile(path.join(liveDir, "accounts.txt"), "utf8");
    return {
      origin,
      model,
      credentials: Object.fromEntries(
        accounts
          .trim()
          .split("\n")
          .map((line) => line.split(": ")),
      ),
    };
  }
  const model = createServer(async (request, response) => {
    try {
      const chunks = [];
      for await (const chunk of request) chunks.push(chunk);
      const { input } = JSON.parse(Buffer.concat(chunks));
      const date = input.blocks.find((block) =>
        block.text.includes("Submission date: 2026-10-04."),
      );
      assert.ok(date, "合成通知书包含投稿日期");
      response.writeHead(200, { "Content-Type": "application/json" }).end(
        JSON.stringify({
          checks: [
            {
              rule_id: "submission_date_recorded",
              conclusion: "compliant",
              severity: "info",
              explanation: "原件支持申报的投稿日期。",
              evidence: [{ source_id: date.source_id }],
            },
          ],
        }),
      );
    } catch (error) {
      t.diagnostic(error.message);
      response.writeHead(500).end();
    }
  });
  model.listen(0, "127.0.0.1");
  await once(model, "listening");
  const server = spawn(
    python,
    [
      path.join(__dirname, "annual_review_browser_server.py"),
      `http://127.0.0.1:${model.address().port}`,
    ],
    { cwd: backend, stdio: ["ignore", "pipe", "inherit"] },
  );
  t.after(async () => {
    if (server.exitCode === null && server.signalCode === null) {
      server.kill();
      await once(server, "exit");
    }
    await new Promise((resolve) => model.close(resolve));
  });
  const output = createInterface({ input: server.stdout });
  const config = await Promise.race([
    once(output, "line").then(([line]) => JSON.parse(line)),
    once(server, "exit").then(([code]) => {
      throw new Error(`浏览器测试服务已退出（${code}）`);
    }),
  ]);
  return {
    ...config,
    origin: `http://127.0.0.1:${config.port}`,
    model: "controlled",
  };
}

async function json(response, status = 200) {
  assert.equal(response.status(), status, await response.text());
  return response.json();
}

async function action(page, endpoint, click, status, method = "POST") {
  const [response] = await Promise.all([
    page.waitForResponse(
      (result) =>
        new URL(result.url()).pathname === `/api/v1${endpoint}` &&
        result.request().method() === method,
    ),
    click(),
  ]);
  return json(response, status);
}

async function login(browser, origin, credentials, username) {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
  });
  page.setDefaultTimeout(10000);
  await page.goto(`${origin}/prototype/`);
  await page.getByRole("textbox", { name: "账号" }).fill(username);
  await page.getByLabel("密码").fill(credentials[username]);
  await page.getByRole("button", { name: "登录工作台" }).click();
  await expect(page.locator(".campus-masthead")).toBeVisible();
  return page;
}

async function archiveDetail(page, id) {
  await openSidebarPage(page, "archives");
  await page.locator(`main [data-action="record:${id}"]`).click();
  const dialog = page.locator("#dialog");
  await expect(dialog.getByText(/有效认定 · 第 [12] 次提交 ·/)).toBeVisible();
  return dialog;
}

async function capture(page, label) {
  if (!liveDir) return;
  const output = path.join(liveDir, "browser-evidence");
  await mkdir(output, { recursive: true });
  await page.screenshot({
    path: path.join(output, `${label}.png`),
    fullPage: true,
  });
  await writeFile(
    path.join(output, `${label}.txt`),
    `${page.url()}\n${await page.locator("body").innerText()}\n`,
  );
}

async function waitForArchive(read, id, version, job) {
  const end = Date.now() + (liveDir ? 180000 : 15000);
  for (;;) {
    const record = await read(`/submissions/${id}`);
    if (record.effective_archive?.version_id === version) return record;
    const state = record.annual_review?.state;
    if (
      ["needs_evidence", "operations", "disputed", "returned"].includes(
        state,
      ) ||
      Date.now() >= end
    ) {
      const run = await read(`/ai-jobs/${job}`);
      assert.fail(
        JSON.stringify({
          id,
          version,
          job,
          state,
          status: run.status,
          error: run.error,
          issues: record.annual_review?.issues,
        }),
      );
    }
    await delay(500);
  }
}

test(
  "红页年度档案更正：刷新回读批准意见，原认定保持有效至新版归档",
  { timeout: 450000 },
  async (t) => {
    const { origin, credentials, model } = await service(t);
    const browser = await chromium.launch();
    t.after(() => browser.close());
    const open = (username) => login(browser, origin, credentials, username);
    const read = (page) => async (endpoint) =>
      json(await page.request.get(`${origin}/api/v1${endpoint}`));
    const [manager, requester] = await Promise.all([
      open("manager"),
      open("student1"),
    ]);
    const title = `年度档案更正验收 ${new Date().toISOString()}`;
    const people = await read(manager)("/people");
    const reviewer = people.find(({ role }) => role === "teacher");
    const owner = await read(requester)("/me");
    assert.ok(reviewer);
    await openSidebarPage(manager, "tasks");
    await manager.getByRole("button", { name: "发布培养任务" }).click();
    const publish = manager.locator("#modal-form");
    await publish.locator('[name="title"]').fill(title);
    await publish.locator('[name="deadline"]').fill("2099-12-31");
    await publish.locator('[name="rule_id"]').selectOption("annual-1");
    await publish.locator('[name="reviewer_id"]').selectOption(reviewer.id);
    await publish.locator(`[name="student_ids"][value="${owner.id}"]`).check();
    const task = await action(
      manager,
      "/cultivation-tasks",
      () => publish.getByRole("button", { name: "确认发布" }).click(),
      201,
    );

    await openSidebarPage(requester, "tasks");
    await requester.locator(`[data-action="task:${task.id}"]`).click();
    const { id } = await action(
      requester,
      "/submissions",
      () => requester.getByRole("button", { name: "开始填写" }).click(),
      201,
    );
    const url = `/submissions/${id}`;
    const editor = requester.locator("#edit-form");
    await editor.locator('[name="title"]').fill(title);
    await editor.locator('[name="summary"]').fill(summary);
    await editor.locator('[name="plan"]').fill(initialPlan);
    const proof = execFileSync(
      python,
      [
        "-c",
        `
import io, sys
from pypdf import PdfReader, PdfWriter
from benchmarks.annual_pi_acceptance import SUBMITTED, notice_pdf
writer = PdfWriter()
writer.add_page(PdfReader(io.BytesIO(notice_pdf(SUBMITTED))).pages[1])
output = io.BytesIO()
writer.write(output)
sys.stdout.buffer.write(output.getvalue())
`,
      ],
      { cwd: backend },
    );
    const { id: fileId } = await action(
      requester,
      `${url}/files`,
      () =>
        editor.locator("#attachments").setInputFiles({
          name: "合成投稿通知书.pdf",
          mimeType: "application/pdf",
          buffer: proof,
        }),
      201,
    );
    await expect(
      editor.getByText("合成投稿通知书.pdf", { exact: true }),
    ).toBeVisible();
    const first = await action(
      requester,
      `${url}/submit`,
      () => editor.getByRole("button", { name: "确认并提交" }).click(),
      202,
    );
    const archived = await waitForArchive(
      read(requester),
      id,
      first.version_id,
      first.ai_job_id,
    );
    assert.equal(archived.effective_archive.number, 1);
    t.diagnostic(`V1 ${first.version_id} · 作业 ${first.ai_job_id} · ${model}`);

    await requester.reload();
    const original = await archiveDetail(requester, id);
    await original.getByRole("button", { name: "申请更正" }).click();
    const reason = "补充下一阶段计划中的时间节点。";
    await original.locator('[name="reason"]').fill(reason);
    const correction = await action(
      requester,
      `${url}/corrections`,
      () => original.getByRole("button", { name: "保存", exact: true }).click(),
      201,
    );
    await requester.close();

    await openSidebarPage(manager, "archives");
    await manager
      .locator(`[data-action="handle-correction:${correction.id}"]`)
      .click();
    const approval = manager.locator("#modal-form");
    await expect(approval.getByText(reason)).toBeVisible();
    await approval.getByLabel("处理决定").selectOption("approve");
    await approval.getByLabel("处理意见").fill(opinion);
    await capture(manager, "manager-approval");
    const decision = await action(
      manager,
      `/corrections/${correction.id}/handle`,
      () => approval.getByRole("button", { name: "保存", exact: true }).click(),
      200,
    );
    assert.equal(decision.status, "opened");

    const student = await open("student1");
    const reopened = await archiveDetail(student, id);
    await capture(student, "student-fresh-archive-menu");
    const expectReopened = async () => {
      await expect(
        reopened.getByText("更正批准意见", { exact: true }),
      ).toBeVisible();
      await expect(reopened.getByText(opinion, { exact: true })).toBeVisible();
      await expect(
        reopened.getByText(
          /有效认定 · 第 1 次提交 ·.*新版本归档前，此认定持续有效/,
        ),
      ).toBeVisible();
      await expect(
        reopened.getByRole("button", { name: "修改报告或上传新证明" }),
      ).toBeVisible();
    };
    await expectReopened();
    const refreshed = await action(
      student,
      url,
      () => reopened.getByRole("button", { name: "刷新审核进度" }).click(),
      200,
      "GET",
    );
    assert.deepEqual(refreshed.effective_archive, archived.effective_archive);
    await expectReopened();
    await student.reload();
    await student.locator(`main [data-action="record:${id}"]`).click();
    await expectReopened();
    await capture(student, "student-refreshed-approval");
    const opened = await read(student)(url);
    assert.equal(
      opened.corrections.find((item) => item.id === correction.id).opinion,
      opinion,
    );
    assert.deepEqual(opened.effective_archive, archived.effective_archive);

    const other = await open("student2");
    await openSidebarPage(other, "archives");
    await expect(
      other.getByRole("heading", { name: "成果档案" }),
    ).toBeVisible();
    await expect(
      other.locator(`main [data-action="record:${id}"]`),
    ).toHaveCount(0);
    const [denial] = await Promise.all([
      other.waitForResponse(
        (result) => new URL(result.url()).pathname === `/api/v1${url}`,
      ),
      other.goto(`${origin}/prototype/?record=${id}#tasks`),
    ]);
    assert.equal(denial.status(), 404);
    await expect(other.locator("#toast")).toBeVisible();
    await expect(other.locator("#dialog")).not.toBeVisible();
    await expect(other.getByText(opinion, { exact: true })).toHaveCount(0);
    const deniedFile = await other.request.get(
      `${origin}/api/v1/files/${fileId}/download`,
    );
    assert.equal(deniedFile.status(), 404);
    await capture(other, "other-student-denied");

    await reopened
      .getByRole("button", { name: "修改报告或上传新证明" })
      .click();
    const working = student.locator("#edit-form");
    const plan = working.locator('[name="plan"]');
    await expect(plan).toHaveValue(initialPlan);
    await plan.fill(changedPlan);
    await action(
      student,
      `${url}/draft`,
      () => working.getByRole("button", { name: "保存草稿" }).click(),
      200,
      "PATCH",
    );
    await expect(working).not.toBeVisible();
    const saved = await read(student)(url);
    assert.equal(saved.draft.form.plan, changedPlan);
    assert.equal(saved.current_version_id, first.version_id);
    assert.equal(saved.effective_archive.snapshot.form.plan, initialPlan);
    await archiveDetail(student, id);
    await expectReopened();
    await reopened
      .getByRole("button", { name: "修改报告或上传新证明" })
      .click();
    await expect(plan).toHaveValue(changedPlan);
    await capture(student, "student-correction-draft");
    const second = await action(
      student,
      `${url}/submit`,
      () => working.getByRole("button", { name: "提交新版并复审" }).click(),
      202,
    );
    const final = await waitForArchive(
      read(student),
      id,
      second.version_id,
      second.ai_job_id,
    );
    assert.equal(final.effective_archive.number, 2);
    assert.equal(final.effective_archive.snapshot.form.plan, changedPlan);
    assert.equal(
      final.corrections.find((item) => item.id === correction.id).status,
      "completed",
    );
    await student.reload();
    const result = await archiveDetail(student, id);
    await expect(result.getByText(/有效认定 · 第 2 次提交 ·/)).toBeVisible();
    await expect(result.getByText("更正批准意见", { exact: true })).toHaveCount(
      0,
    );
    await capture(student, "student-v2-archived");
    t.diagnostic(
      `V2 ${second.version_id} · 作业 ${second.ai_job_id} · 更正 ${correction.id}`,
    );

    if (liveDir) {
      const jobData = await Promise.all(
        [first, second].map(async ({ ai_job_id, version_id }) => {
          const job = await read(student)(`/ai-jobs/${ai_job_id}`);
          assert.equal(job.status, "succeeded");
          assert.equal(job.mode, "pi");
          return {
            id: ai_job_id,
            version: version_id,
            mode: job.mode,
            status: job.status,
          };
        }),
      );
      const receipt = {
        at: new Date().toISOString(),
        model,
        task: task.id,
        id,
        correction: correction.id,
        jobs: jobData,
        opinion,
        afterApproval: opened.effective_archive,
        afterResubmission: final.effective_archive,
        otherStudent: { detail: denial.status(), file: deniedFile.status() },
      };
      await writeFile(
        path.join(liveDir, "result.json"),
        JSON.stringify(receipt, null, 2) + "\n",
      );
    }
  },
);
