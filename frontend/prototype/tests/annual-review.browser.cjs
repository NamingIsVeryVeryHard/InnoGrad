const { openSidebarPage } = require("./open-sidebar-page.cjs");
const assert = require("node:assert/strict");
const { execFileSync, spawn } = require("node:child_process");
const { createHash, randomUUID } = require("node:crypto");
const { appendFile, mkdir, readFile, writeFile } = require("node:fs/promises");
const { createServer } = require("node:http");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { after, before, test } = require("node:test");
const { chromium } = require("playwright");

const api = "/api/v1";
const backend = path.resolve(__dirname, "../../../backend");
const evidenceDir = process.env.VISUAL_ACCEPTANCE_DIR;
const nativeUrl = process.env.INNOGRAD_NATIVE_REVIEW_URL;
const campusRun = process.env.CAMPUS_ANNUAL_RUN_DIR;
const testPython =
  process.env.INNOGRAD_TEST_PYTHON ||
  path.join(backend, ".venv", "bin", "python");
const issueId = "submission_date_recorded";
const studentNote = "请核对通知书第 2 页的投稿日期。";
const controlledTest = nativeUrl ? test.skip : test;
const modelInputs = [];
const failedVersions = new Set();
let model,
  server,
  origin,
  credentials,
  browser,
  blocked,
  release,
  resumeRecovery;

function pdf(name, ...pages) {
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    `<< /Type /Pages /Kids [${pages.map((_, i) => `${4 + i * 2} 0 R`).join(" ")}] /Count ${pages.length} >>`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  for (const [index, text] of pages.entries()) {
    const stream = `BT /F1 16 Tf 45 750 Td (${text}) Tj ET\n`;
    objects.push(
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents ${5 + index * 2} 0 R >>`,
      `<< /Length ${stream.length} >>\nstream\n${stream}endstream`,
    );
  }
  let source = "%PDF-1.4\n";
  const offsets = [];
  for (const [index, object] of objects.entries()) {
    offsets.push(source.length);
    source += `${index + 1} 0 obj\n${object}\nendobj\n`;
  }
  const start = source.length;
  source += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  source += offsets
    .map((offset) => `${String(offset).padStart(10, "0")} 00000 n \n`)
    .join("");
  source += `trailer\n<< /Root 1 0 R /Size ${objects.length + 1} >>\nstartxref\n${start}\n%%EOF\n`;
  return { name, mimeType: "application/pdf", buffer: Buffer.from(source) };
}

const page1 =
  "Synthetic journal submission acknowledgement for InnoGrad acceptance";
const date1 = "Manuscript submission date: 2026-05-18";
const date2 = "Manuscript submission date: 2026-05-19";
const noDate =
  "Receipt issued on 2026-06-01. This document lists no submission date.";
const primary = pdf("投稿通知书.pdf", page1, date1);
const noProof = pdf("无投稿日期通知书.pdf", page1, noDate);
const contradiction = pdf("编辑部提交记录.pdf", page1, date2);
const replacement = pdf(
  "V2-最终原件.pdf",
  "Replacement evidence for the second frozen version",
  date1,
);

const paperTitle = "离开后收到审核结果的论文";
const revisedContribution = "补充本人设计实验并分析结果的说明";
let allowPaperReview;

function paperReview({ form, blocks }) {
  const corrected = form.contribution === revisedContribution;
  const { file_id, page_number, text } = blocks[0];
  return {
    checks: [
      {
        rule_id: "MATERIAL_EVIDENCE",
        conclusion: corrected ? "compliant" : "non_compliant",
        severity: "info",
        explanation: corrected
          ? "已核对本人贡献"
          : "原件记载了实验设计与分析，申报仅填写了参与实验",
        suggestion: corrected ? "" : "请补充本人贡献",
        evidence: [{ file_id, page_number, quote: text.trim() }],
      },
    ],
  };
}

function mockReview(input) {
  const { blocks, form, clarifications } = input;
  const cite = (block) => {
    assert.ok(block.source_id);
    return { source_id: block.source_id };
  };
  const references = blocks.filter((block) => block.page_number === 1);
  assert.ok(references.length);
  const hint = clarifications.find((item) => item.rule_id === issueId);
  const indicated = blocks.find(
    (block) =>
      block.file_id === hint?.file_id && block.page_number === hint.page_number,
  );
  const dates = blocks.filter((block) =>
    /^Manuscript submission date:/m.test(block.text),
  );
  const supports =
    form.summary.startsWith("齐全") ||
    form.summary.startsWith("恢复") ||
    form.summary.startsWith("持续") ||
    form.summary.startsWith("新版") ||
    indicated?.text.includes(date1);
  const conflict =
    hint && new Set(dates.map((block) => block.text.trim())).size > 1;
  return {
    checks: [
      {
        rule_id: "acknowledgement_present",
        conclusion: "compliant",
        severity: "info",
        explanation: "已核对每份附件的通知书首页。",
        evidence: references.map(cite),
      },
      {
        rule_id: issueId,
        conclusion: supports && !conflict ? "compliant" : "unable_to_determine",
        severity: "info",
        explanation: conflict
          ? "两份有效证明的投稿日期相互冲突。"
          : supports
            ? "原件支持申报的投稿日期。"
            : hint
              ? "指定页没有投稿日期。"
              : "未找到投稿日期。",
        suggestion:
          supports && !conflict
            ? ""
            : "请提供记录投稿日期的通知书或指出原文位置。",
        evidence: conflict
          ? dates.map(cite)
          : [cite(indicated || (supports ? dates[0] : references[0]))],
        ...(conflict
          ? { issue_kind: "conflicting_evidence" }
          : !supports
            ? { issue_kind: "missing_evidence" }
            : {}),
      },
    ],
  };
}

before(
  async () => {
    if (campusRun) {
      const service = JSON.parse(
        await readFile(path.join(campusRun, "services.json"), "utf8"),
      );
      origin = service.url;
      assert.equal(new URL(origin).hostname, "127.0.0.1");
      credentials = Object.fromEntries(
        (await readFile(path.join(campusRun, "accounts.txt"), "utf8"))
          .trim()
          .split("\n")
          .map((line) => line.split(": ")),
      );
      browser = await chromium.launch();
      return;
    }
    model = createServer(async (request, response) => {
      try {
        assert.equal(request.url, "/review");
        const chunks = [];
        for await (const chunk of request) chunks.push(chunk);
        const { schema_version, input } = JSON.parse(Buffer.concat(chunks));
        assert.equal(schema_version, "1.0");
        if (input.form.title === paperTitle) {
          await allowPaperReview;
          response
            .writeHead(200, { "Content-Type": "application/json" })
            .end(JSON.stringify(paperReview(input)));
          return;
        }
        assert.equal(input.kind, "annual");
        modelInputs.push(input);
        const count = modelInputs.filter(
          (body) => body.version_id === input.version_id,
        ).length;
        if (input.form.summary.startsWith("旧版")) {
          await new Promise((resolve) => {
            release = resolve;
            blocked = input.version_id;
          });
        }
        if (
          (input.form.summary.startsWith("恢复") && count === 1) ||
          (input.form.summary.startsWith("持续") &&
            !failedVersions.has(input.version_id))
        ) {
          response.writeHead(503).end();
          return;
        }
        if (input.form.summary.startsWith("恢复") && count === 2) {
          await new Promise((resolve) => {
            resumeRecovery = resolve;
          });
        }
        response
          .writeHead(200, { "Content-Type": "application/json" })
          .end(JSON.stringify(mockReview(input)));
      } catch (error) {
        response.writeHead(500).end();
        process.stderr.write(error.stack + "\n");
      }
    });
    await new Promise((resolve, reject) => {
      model.once("error", reject);
      model.listen(0, "127.0.0.1", resolve);
    });
    server = spawn(
      testPython,
      [
        path.join(__dirname, "annual_review_browser_server.py"),
        nativeUrl || `http://127.0.0.1:${model.address().port}`,
        ...(nativeUrl ? ["--native"] : []),
      ],
      {
        cwd: backend,
        stdio: ["ignore", "pipe", "inherit"],
      },
    );
    const config = await new Promise((resolve, reject) => {
      const output = createInterface({ input: server.stdout });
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
    await eventually(async () =>
      assert.ok((await fetch(origin + "/health")).ok),
    );
    browser = await chromium.launch();
    if (evidenceDir) await mkdir(evidenceDir, { recursive: true });
  },
  { timeout: 30_000 },
);

after(async () => {
  release?.();
  resumeRecovery?.();
  try {
    await browser?.close();
  } finally {
    if (server?.pid && server.exitCode === null && server.signalCode === null) {
      await new Promise((resolve) => {
        server.once("exit", resolve);
        server.kill();
      });
    }
    if (model?.listening) await new Promise((resolve) => model.close(resolve));
  }
});

async function eventually(check, timeout = 15_000) {
  const end = Date.now() + timeout;
  while (true) {
    try {
      return await check();
    } catch (error) {
      if (Date.now() >= end) throw error;
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
  }
}

async function json(response, status = 200) {
  assert.equal(response.status(), status, await response.text());
  return response.json();
}

async function login(t, username, entry = "/prototype/") {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  await page.goto(origin + entry);
  const form = page.locator(
    entry === "/console.html" ? "#loginForm" : "#auth-form",
  );
  await form.locator("[name=username]").fill(username);
  await form.locator('input[type="password"]').fill(credentials[username]);
  await form.locator("button").click();
  await page
    .locator(
      entry === "/console.html"
        ? '#identity button:has-text("退出")'
        : ".campus-masthead",
    )
    .waitFor();
  return page;
}

async function get(page, endpoint, status) {
  return json(await page.request.get(origin + api + endpoint), status);
}

async function action(page, endpoint, click, method = "POST", status = 200) {
  const [response] = await Promise.all([
    page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === api + endpoint &&
        response.request().method() === method,
    ),
    click(),
  ]);
  return json(response, status);
}

async function createTask(student, manager, title) {
  const [owner, people] = await Promise.all([
    get(student, "/me"),
    get(manager, "/people"),
  ]);
  const managerForm = manager.locator("#taskForm");
  await managerForm.locator("[name=title]").fill(title);
  await managerForm.locator("[name=period]").fill("2026");
  await managerForm.locator("[name=deadline]").fill("2099-12-31T23:00");
  await managerForm
    .locator("[name=reviewer_id]")
    .selectOption(
      people.find(
        (person) => person.role === "teacher" && person.name !== "合成协同导师",
      ).id,
    );
  await managerForm.locator(`[name=student_ids][value="${owner.id}"]`).check();
  return action(
    manager,
    "/cultivation-tasks",
    () => managerForm.locator("button").click(),
    "POST",
    201,
  );
}

async function submit(student, manager, title, files, options = {}) {
  const task = options.task || (await createTask(student, manager, title));
  await openSidebarPage(student, "tasks");
  await student.locator(`.task-card [data-action="task:${task.id}"]`).click();
  const { id } = await action(
    student,
    "/submissions",
    () => student.locator(`[data-action="start-task:${task.id}"]`).click(),
    "POST",
    201,
  );
  const form = student.locator("#edit-form");
  await form.locator("[name=title]").fill(title);
  await form
    .locator("[name=summary]")
    .fill(options.summary || `${title}。本年度投稿一份合成稿件。`);
  await form.locator("[name=plan]").fill("下一阶段核对实验数据。");
  const originals = [];
  for (const file of files) {
    originals.push(
      await action(
        student,
        `/submissions/${id}/files`,
        () => form.locator("#attachments").setInputFiles(file),
        "POST",
        201,
      ),
    );
    await form
      .locator("#attached")
      .getByText(file.name, { exact: true })
      .waitFor();
  }
  const version = await action(
    student,
    `/submissions/${id}/submit`,
    () => form.locator("[value=submit]").click(),
    "POST",
    202,
  );
  await student.locator("[data-annual-review]").waitFor();
  return { id, taskId: task.id, version, originals };
}

async function state(page, id, target) {
  return eventually(async () => {
    const record = await get(page, `/submissions/${id}`);
    assert.equal(record.annual_review?.state, target);
    return record;
  });
}

async function display(page, label) {
  const section = page.locator("[data-annual-review]");
  const previous = await section.elementHandle();
  await section.getByRole("button", { name: "刷新审核进度" }).click();
  await previous.waitForElementState("hidden", { timeout: 10_000 });
  await section.getByRole("status").filter({ hasText: label }).waitFor();
  return section;
}

async function noTodo(page, submissionId) {
  await page.locator('.nav[data-page="dashboard"]').click();
  const todo = page.locator(".dashboard-grid .card").first();
  await todo.getByText("0 项", { exact: true }).waitFor();
  await page
    .locator(".hero")
    .getByText(/0 份材料待我审核/)
    .waitFor();
  const badge = page.locator('.nav[data-page="reviews"] .count');
  assert.equal(await badge.count(), 0);
  assert.equal(
    await todo.locator(`[data-action="record:${submissionId}"]`).count(),
    0,
  );
  await page.locator('.nav[data-page="reviews"]').click();
  await page.getByText("暂无审核任务", { exact: true }).waitFor();
  assert.equal(await badge.count(), 0);
  assert.ok(
    (await get(page, "/review-queue")).every(
      (row) => row.submission_id !== submissionId,
    ),
  );
}

async function screenshot(page, name) {
  if (evidenceDir)
    await page.screenshot({ path: path.join(evidenceDir, name + ".png") });
}

async function supplement(student, document, note = studentNote) {
  const issue = student.locator(`[data-annual-issue="${issueId}"]`);
  await issue.getByText("已交过证明，标出原文位置", { exact: true }).click();
  const form = issue.locator('[data-annual-action="supplement"]');
  await form.locator("[name=note]").fill(note);
  await form.locator("[name=file_id]").selectOption(document.originals[0].id);
  await form.locator("[name=page_number]").fill("2");
  return action(
    student,
    `/submissions/${document.id}/annual-review/supplement`,
    () => form.getByRole("button").click(),
    "POST",
    202,
  );
}

async function rootReviewCount(teacher) {
  await action(
    teacher,
    "/submissions",
    () => teacher.locator("#refresh").click(),
    "GET",
  );
  return teacher
    .locator("#stats .stat")
    .filter({ hasText: "待复核" })
    .locator("strong");
}

async function publishCampusAnnual(manager, student, teacher, title) {
  await openSidebarPage(manager, "tasks");
  await manager
    .getByRole("button", { name: "发布培养任务", exact: true })
    .click();
  const form = manager.locator("#modal-form");
  await form.locator("[name=title]").fill(title);
  await form.locator("[name=deadline]").fill("2027-06-15");
  await form.locator("[name=rule_id]").selectOption("annual-1");
  await form
    .locator("[name=reviewer_id]")
    .selectOption((await get(teacher, "/me")).id);
  await form
    .locator(`[name=student_ids][value="${(await get(student, "/me")).id}"]`)
    .check();
  return action(
    manager,
    "/cultivation-tasks",
    () => form.getByRole("button", { name: "确认发布" }).click(),
    "POST",
    201,
  );
}

async function downloadCampusArchive(student, document, fixture, directory) {
  await student.locator("#dialog [data-close]").last().click();
  await openSidebarPage(student, "archives");
  await student.locator(`[data-action="record:${document.id}"]`).click();
  const dialog = student.locator("#dialog");
  await dialog.getByText(/有效认定 · 第 1 次提交/).waitFor();
  const fileId = document.originals[0].id;
  const download = async (target, file) => {
    const [item] = await Promise.all([
      student.waitForEvent("download"),
      target.click(),
    ]);
    const destination = path.join(directory, file);
    await item.saveAs(destination);
    return readFile(destination);
  };
  const original = await download(
    dialog.locator(`.file [data-action="file:${fileId}"]`),
    "download.pdf",
  );
  assert.deepEqual(original, fixture.buffer);
  const exported = await action(
    student,
    "/exports",
    () => dialog.getByText("生成归档导出", { exact: true }).click(),
    "POST",
    202,
  );
  await eventually(async () =>
    assert.equal(
      (await get(student, `/exports/${exported.id}`)).status,
      "succeeded",
    ),
  );
  const refresh = dialog.getByRole("button", { name: "刷新导出状态" });
  if (await refresh.isVisible()) await refresh.click();
  const manifest = JSON.parse(
    await download(
      dialog.getByRole("button", { name: "下载归档清单" }),
      "manifest.json",
    ),
  );
  assert.equal(manifest.records.length, 1);
  const [record] = manifest.records;
  assert.equal(record.submission_id, document.id);
  assert.equal(record.version_id, document.version.version_id);
  assert.equal(record.version_number, 1);
  assert.deepEqual(record.snapshot.file_ids, [fileId]);
  assert.equal(record.snapshot.file_roles[fileId], "other_proof");
  assert.deepEqual(record.files, [
    {
      file_id: fileId,
      name: fixture.name,
      size: original.length,
      sha256: createHash("sha256").update(original).digest("hex"),
    },
  ]);
  return record;
}

test("红色工作台真实年度报告同版补证", { skip: !campusRun }, async (t) => {
  const data = JSON.parse(
    execFileSync(
      testPython,
      [
        "-c",
        `
import base64, json
from benchmarks.annual_pi_acceptance import FORM, SUBMITTED, ACCEPTED, notice_pdf
print(json.dumps(dict(summary=FORM['summary'], files=[base64.b64encode(notice_pdf(line)).decode()
    for line in (SUBMITTED, ACCEPTED, "Submission date: 2026-10-05.")])))
`,
      ],
      { cwd: backend, encoding: "utf8" },
    ),
  );
  const round = process.env.CAMPUS_ANNUAL_ROUND || "1";
  const title = "校园年度补证复验";
  const note =
    "本次申报只对应第 2 页的稿件 SYN-RIVER-029。第 1 页的 SYN-RIVER-014 属于另一条记录，和本次申报无关。请核对第 2 页的 Submission date。";
  for (const [sample, indices] of Object.entries({
    positive: [0],
    negative: [1],
    conflict: [0, 2],
  })) {
    await t.test(sample, async (t) => {
      const directory = path.join(campusRun, "browser-runs", round, sample);
      await mkdir(directory, { recursive: true });
      const journal = path.join(directory, "events.jsonl");
      const verifyExisting = process.env.CAMPUS_ANNUAL_VERIFY_EXISTING === "1";
      if (!verifyExisting) await writeFile(journal, "", { flag: "wx" });
      const record = (event, value) =>
        appendFile(journal, JSON.stringify({ event, value }) + "\n");
      const [student, manager, teacher] = await Promise.all(
        ["student1", "manager", "teacher"].map((user) => login(t, user)),
      );
      const capture = async (page, name) => {
        await writeFile(
          path.join(directory, name + ".txt"),
          await page.locator("body").innerText(),
        );
        await page.screenshot({
          path: path.join(directory, name + ".png"),
          fullPage: true,
        });
      };
      const fixtures = indices.map((index) => ({
        name: index === 2 ? "编辑部提交记录.pdf" : "两页合订通知书.pdf",
        mimeType: "application/pdf",
        buffer: Buffer.from(data.files[index], "base64"),
      }));
      async function submitAndSupplement() {
        const task = await publishCampusAnnual(
          manager,
          student,
          teacher,
          `${title} ${sample} ${round}`,
        );
        await capture(manager, "published");
        const document = await submit(student, manager, title, fixtures, {
          task,
          summary: data.summary,
        });
        await record("submission", document);
        const initial = await terminal(document.version.ai_job_id);
        await record("initial", initial);
        assert.equal(initial.status, "succeeded", initial.error);
        await display(student, "待补充证明");
        await capture(student, "initial");
        const named = student.locator(`[data-annual-issue="${issueId}"]`);
        const cards = student.locator("[data-annual-issue]");
        const dateIssue = (await named.count())
          ? named
          : cards.filter({ hasText: /投稿日期|投稿时间/ }).first();
        await dateIssue
          .locator("summary")
          .filter({
            hasText: /已交过证明，标出原文位置|说明本次申报对应哪份证明/,
          })
          .click();
        const form = dateIssue.locator('[data-annual-action="supplement"]');
        await form.locator("[name=note]").fill(note);
        await form
          .locator("[name=file_id]")
          .selectOption(document.originals[0].id);
        await form.locator("[name=page_number]").fill("2");
        await capture(student, "supplement");
        const endpoint = `/submissions/${document.id}/annual-review/supplement`;
        const [request, accepted] = await Promise.all([
          student.waitForRequest(
            (value) =>
              value.url().endsWith(endpoint) && value.method() === "POST",
          ),
          action(
            student,
            endpoint,
            () => form.getByRole("button").click(),
            "POST",
            202,
          ),
        ]);
        await record("supplement", {
          request: request.postDataJSON(),
          job: accepted.id,
        });
        return { document, jobId: accepted.id };
      }
      async function existingSupplement() {
        const events = (await readFile(journal, "utf8"))
          .trim()
          .split("\n")
          .map(JSON.parse);
        const document = events.find(
          (item) => item.event === "submission",
        ).value;
        const jobId = events.find((item) => item.event === "supplement").value
          .job;
        await student.goto(`${origin}/prototype/?record=${document.id}#tasks`);
        await student.locator("[data-annual-review]").waitFor();
        return { document, jobId };
      }
      const terminal = (id) =>
        eventually(async () => {
          const job = await get(student, `/ai-jobs/${id}`);
          assert.ok(["succeeded", "failed", "cancelled"].includes(job.status));
          return job;
        }, 750_000);
      const { document, jobId } = verifyExisting
        ? await existingSupplement()
        : await submitAndSupplement();
      const reviewed = await terminal(jobId);
      await record("reviewed", reviewed);
      let detail = await get(student, `/submissions/${document.id}`);
      if (["approved", "archive_pending"].includes(detail.annual_review.state))
        detail = await state(student, document.id, "archived");
      await record("outcome", detail);
      const section = await display(
        student,
        detail.annual_review.state === "archived" ? "已归档" : "待补充证明",
      );
      await section.getByText(/本次审核报告 · 第 1 次提交/).click();
      await capture(student, "outcome");
      await noTodo(teacher, document.id);
      await capture(teacher, "teacher-queue");
      await teacher.locator(".nav[data-page=dashboard]").click();
      await teacher
        .locator(".hero")
        .getByText(/0 份材料待我审核/)
        .waitFor();
      await capture(teacher, "teacher-home");
      assert.equal(reviewed.status, "succeeded", reviewed.error);
      assert.equal(reviewed.version_id, document.version.version_id);
      assert.equal(detail.versions.length, 1);
      assert.equal(
        detail.annual_review.state,
        sample === "positive" ? "archived" : "needs_evidence",
      );
      const secondPage = reviewed.result.checks
        .flatMap((check) => check.evidence)
        .filter((item) => item.page_number === 2);
      if (sample === "positive") {
        assert.ok(
          secondPage.some(
            (item) =>
              item.file_id === document.originals[0].id &&
              item.quote.includes("Submission date: 2026-10-04."),
          ),
        );
        assert.equal(detail.decisions.length, 1);
        assert.equal(
          detail.effective_archive.version_id,
          document.version.version_id,
        );
        await record(
          "download",
          await downloadCampusArchive(
            student,
            document,
            fixtures[0],
            directory,
          ),
        );
      } else {
        assert.equal(detail.effective_archive, null);
        assert.equal(detail.decisions.length, 0);
        const issues = detail.annual_review.issues;
        if (sample === "negative") {
          const issue = issues.find((item) =>
            /投稿日期|投稿时间/.test(item.suggestion),
          );
          assert.ok(issue, "学生应看到缺少投稿日期的具体说明");
          assert.ok(
            await section
              .getByText(issue.suggestion, { exact: true })
              .first()
              .isVisible(),
          );
        } else {
          const conflict = issues.find(
            (item) => item.issue_kind === "conflicting_evidence",
          );
          assert.ok(conflict);
          for (const [index, day] of ["04", "05"].entries()) {
            assert.ok(
              conflict.evidence.some(
                (item) =>
                  item.file_id === document.originals[index].id &&
                  item.page_number === 2 &&
                  item.quote.includes(`2026-10-${day}`),
              ),
            );
          }
          await section
            .getByText(/两份证明的内容不一致/)
            .first()
            .waitFor();
        }
      }
    });
  }
});

// 原生与受控验收共用页面操作，原生样本复用后端两页通知书对照。
test(
  "绿色控制台正式提交、同版补证、教师逐项裁定与跨入口回读",
  { timeout: nativeUrl ? 900_000 : 90_000 },
  async (t) => {
    const [student, manager, teacher] = await Promise.all([
      login(t, "student1", "/console.html"),
      login(t, "manager", "/console.html"),
      login(t, "teacher", "/console.html"),
    ]);
    const baseline = Number(await (await rootReviewCount(teacher)).innerText());
    const data = nativeUrl
      ? JSON.parse(
          execFileSync(
            testPython,
            [
              "-c",
              `
import base64, json
from benchmarks.annual_pi_acceptance import FORM, STUDENT_NOTE, SUBMITTED, ACCEPTED, notice_pdf
print(json.dumps(dict(summary=FORM['summary'], note=STUDENT_NOTE, cases=[dict(line=line, data=base64.b64encode(notice_pdf(line)).decode()) for line in (SUBMITTED, ACCEPTED)])))
`,
            ],
            { cwd: backend, encoding: "utf8" },
          ),
        )
      : null;
    for (const [idx, target] of ["archived", "needs_evidence"].entries()) {
      await t.test(
        idx ? "仅有录用或签发日期，学生可申请老师处理" : "有投稿日期，同版归档",
        async (t) => {
          const title = `绿色入口原件核对 ${idx + 1}`;
          const fixture = data
            ? {
                name: "通知书.pdf",
                mimeType: "application/pdf",
                buffer: Buffer.from(data.cases[idx].data, "base64"),
              }
            : [primary, noProof][idx];
          const line = data?.cases[idx].line || [date1, noDate][idx];
          await createTask(student, manager, title);
          await student.locator("#refresh").click();
          const task = student.locator("#tasks > div").filter({
            has: student.getByRole("heading", { name: title, exact: true }),
          });
          const { id } = await action(
            student,
            "/submissions",
            () => task.getByRole("button", { name: "填写报告" }).click(),
            "POST",
            201,
          );
          const form = student.locator("#draftForm");
          await form
            .locator("[name=summary]")
            .fill(data?.summary || "本年度申报了一项合成投稿记录。");
          const file = await action(
            student,
            `/submissions/${id}/files`,
            () => form.locator("input[type=file]").setInputFiles(fixture),
            "POST",
            201,
          );
          await form.getByText(`已关联附件 · ${fixture.name}`).waitFor();
          const submit = await action(
            student,
            `/submissions/${id}/submit`,
            () => form.getByRole("button", { name: "确认并正式提交" }).click(),
            "POST",
            202,
          );
          const section = student.locator("#detail [data-annual-review]");
          const status = section.getByRole("status");
          await status
            .filter({ hasText: "待补充证明" })
            .waitFor({ timeout: nativeUrl ? 370_000 : 20_000 });
          const initial = await get(student, `/ai-jobs/${submit.ai_job_id}`);
          assert.equal(initial.mode, nativeUrl ? "pi" : "agent");
          assert.equal(initial.status, "succeeded");
          assert.equal(
            await (await rootReviewCount(teacher)).innerText(),
            String(baseline),
          );
          const reviewJob = await supplement(
            student,
            { id, originals: [file] },
            data?.note || studentNote,
          );
          assert.notEqual(reviewJob.id, submit.ai_job_id);
          await eventually(
            async () => {
              const job = await get(student, `/ai-jobs/${reviewJob.id}`);
              assert.equal(
                job.status,
                "succeeded",
                `${job.status} ${job.error || ""}`,
              );
            },
            nativeUrl ? 370_000 : 20_000,
          );
          const record = await state(student, id, target);
          assert.equal(record.current_version_id, submit.version_id);
          assert.equal(record.versions.length, 1);
          await display(student, idx ? "待补充证明" : "已归档");
          await section.getByText(/本次审核报告 · 第 1 次提交/).click();
          const citation = section
            .locator("details[open] blockquote")
            .filter({ hasText: line })
            .first();
          await citation.waitFor();
          const originalLink = citation
            .locator("..")
            .getByRole("link", { name: /第 2 页/ });
          assert.equal(
            await originalLink.getAttribute("href"),
            `${api}/files/${file.id}/download#page=2`,
          );
          if (!idx) {
            const [download] = await Promise.all([
              student.waitForEvent("download"),
              originalLink.click(),
            ]);
            assert.deepEqual(
              await readFile(await download.path()),
              fixture.buffer,
            );
          }
          await citation.scrollIntoViewIfNeeded();
          await screenshot(
            student,
            idx ? "root-student-missing" : "root-student-archived",
          );
          assert.equal(
            await (await rootReviewCount(teacher)).innerText(),
            String(baseline),
          );
          t.diagnostic(
            `${initial.mode} V1 ${submit.version_id} 初审 ${submit.ai_job_id} 复审 ${reviewJob.id} 第 2 页 ${line} → ${target}`,
          );
          if (!idx) return;
          const issue = section.locator(`[data-annual-issue="${issueId}"]`);
          await issue
            .getByText("对结果有异议，请老师处理", { exact: true })
            .click();
          const appeal = issue.locator('[data-annual-action="appeal"]');
          const note = "请裁定第 2 页通知书能否证明投稿日期。";
          await appeal.locator("textarea").fill(note);
          await action(student, `/submissions/${id}/annual-review/appeal`, () =>
            appeal.getByRole("button").click(),
          );
          const count = await rootReviewCount(teacher);
          await eventually(async () =>
            assert.equal(await count.innerText(), String(baseline + 1)),
          );
          await teacher
            .locator("#records button")
            .filter({ hasText: "待老师处理" })
            .click();
          const disputed = teacher.locator(`[data-annual-issue="${issueId}"]`);
          await disputed.getByText(note, { exact: false }).waitFor();
          const decision = disputed.locator('[data-annual-action="decision"]');
          const opinion = "请补交载有投稿日期的回执。";
          await decision.locator("textarea").fill(opinion);
          await decision.locator("select").selectOption("returned");
          await decision.scrollIntoViewIfNeeded();
          await screenshot(teacher, "root-teacher-decision");
          await action(
            teacher,
            `/submissions/${id}/annual-review/decision`,
            () => decision.getByRole("button").click(),
          );
          await eventually(async () =>
            assert.equal(await count.innerText(), String(baseline)),
          );
          await student.goto(`${origin}/prototype/?record=${id}#tasks`);
          const result = student.locator("#dialog [data-annual-review]");
          await result
            .getByRole("status")
            .filter({ hasText: "已退回修改" })
            .waitFor();
          await result.getByText(opinion, { exact: true }).waitFor();
          await screenshot(student, "campus-student-decision");
        },
      );
    }
  },
);

async function disputedTeacher(teacher, id) {
  await teacher.locator('.nav[data-page="dashboard"]').click();
  const todo = teacher.locator(".dashboard-grid .card").first();
  await todo.locator(`[data-action="record:${id}"]`).waitFor();
  await teacher
    .locator(".hero")
    .getByText(/1 份材料待我审核/)
    .waitFor();
  const badge = teacher.locator('.nav[data-page="reviews"] .count');
  assert.equal(await badge.textContent(), "1");
  await teacher.locator('.nav[data-page="reviews"]').click();
  await teacher.getByText(/1 份材料待处理/).waitFor();
  assert.equal(await badge.textContent(), "1");
  await teacher
    .locator(`[data-action="record:${id}"]`)
    .getByText("查看争议项", { exact: false })
    .click();
  return display(teacher, "待老师处理");
}

controlledTest(
  "齐全材料从校园端提交后自动归档，无额外确认或教师待办",
  { timeout: 30_000 },
  async (t) => {
    const [student, manager, teacher] = await Promise.all([
      login(t, "student1"),
      login(t, "manager", "/console.html"),
      login(t, "teacher"),
    ]);
    const document = await submit(student, manager, "齐全材料", [primary]);
    const section = student.locator("[data-annual-review]");
    await section.getByRole("status").filter({ hasText: "已归档" }).waitFor();
    const record = await state(student, document.id, "archived");
    assert.equal(await section.locator("form").count(), 0);
    assert.equal(
      record.effective_archive.version_id,
      document.version.version_id,
    );
    assert.equal(record.decisions.length, 1);
    await noTodo(teacher, document.id);
  },
);

controlledTest(
  "同样的第 2 页说明重新读取原件，有日期归档、无日期保留疑点",
  { timeout: 50_000 },
  async (t) => {
    const [student, manager, teacher] = await Promise.all([
      login(t, "student1"),
      login(t, "manager", "/console.html"),
      login(t, "teacher"),
    ]);
    for (const [label, fixture, target, source] of [
      ["原文支持", primary, "archived", date1],
      ["原文缺证", noProof, "needs_evidence", noDate],
    ]) {
      const document = await submit(student, manager, label, [fixture]);
      const first = await state(student, document.id, "needs_evidence");
      await display(student, "待补充证明");
      const issue = student.locator(`[data-annual-issue="${issueId}"]`);
      await issue.getByRole("heading", { name: "论文投稿日期" }).waitFor();
      assert.ok(!(await issue.innerText()).includes(issueId));
      await issue
        .getByText("已交过证明，标出原文位置", { exact: true })
        .waitFor();
      if (target === "archived")
        await screenshot(student, "annual-student-evidence");
      await student.locator("#dialog [data-close]").last().click();
      await student.locator('.nav[data-page="dashboard"]').click();
      const todo = student.locator(".dashboard-grid .card").first();
      await todo.locator(`[data-action="record:${document.id}"]`).click();
      await supplement(student, document);
      const reviewed = await eventually(async () => {
        const record = await state(student, document.id, target);
        assert.notEqual(
          record.annual_review.job_id,
          first.annual_review.job_id,
        );
        return record;
      });
      const [initial, request] = modelInputs.filter(
        (input) => input.version_id === document.version.version_id,
      );
      assert.deepEqual(initial.clarifications, []);
      const indicated = request.blocks.find(
        (block) =>
          block.file_id === document.originals[0].id && block.page_number === 2,
      );
      assert.deepEqual(request.clarifications, [
        {
          rule_id: issueId,
          file_id: document.originals[0].id,
          page_number: 2,
          statement: studentNote,
          selected_source_ids: [indicated.source_id],
        },
      ]);
      assert.equal(indicated.text.trim(), source);
      assert.equal(reviewed.current_version_id, document.version.version_id);
      assert.equal(reviewed.versions.length, 1);
      const section = await display(
        student,
        target === "archived" ? "已归档" : "待补充证明",
      );
      if (target === "needs_evidence") {
        await section.getByText("核对说明与原件", { exact: true }).click();
        await section
          .getByText("指定页没有投稿日期。", { exact: true })
          .waitFor();
        await section
          .getByText("请提供记录投稿日期的通知书或指出原文位置。", {
            exact: true,
          })
          .waitFor();
        const unresolved = section.locator(`[data-annual-issue="${issueId}"]`);
        await unresolved.getByText(noDate, { exact: true }).waitFor();
        const original = unresolved.getByRole("link", { name: /第 2 页/ });
        assert.equal(
          await original.getAttribute("href"),
          `${api}/files/${document.originals[0].id}/download#page=2`,
        );
        assert.equal(reviewed.effective_archive, null);
      } else {
        await section.getByText(/本次审核报告 · 第 1 次提交/).click();
        await section.getByText(date1, { exact: true }).waitFor();
        const job = await get(
          student,
          `/ai-jobs/${reviewed.annual_review.job_id}`,
        );
        const check = job.result.checks.find(
          (item) => item.rule_id === issueId,
        );
        assert.deepEqual(check.evidence, [
          {
            source_id: indicated.source_id,
            file_id: document.originals[0].id,
            page_number: 2,
            paragraph_id: null,
            quote: date1,
          },
        ]);
      }
      await noTodo(teacher, document.id);
      await student.locator("#dialog [data-close]").last().click();
    }
  },
);

controlledTest(
  "原件冲突由学生核对并修正，只有主动申诉才进入老师待办",
  { timeout: 50_000 },
  async (t) => {
    const [student, manager, teacher, observer, campusManager] =
      await Promise.all([
        login(t, "student1"),
        login(t, "manager", "/console.html"),
        login(t, "teacher"),
        login(t, "observer"),
        login(t, "manager"),
      ]);
    for (const kind of ["冲突", "申诉"]) {
      const document = await submit(
        student,
        manager,
        kind,
        kind === "冲突" ? [primary, contradiction] : [noProof],
      );
      await state(student, document.id, "needs_evidence");
      await display(student, "待补充证明");
      await noTodo(teacher, document.id);
      await noTodo(campusManager, document.id);
      if (kind === "冲突") {
        await supplement(student, document);
        const conflict = await state(student, document.id, "needs_evidence");
        assert.equal(conflict.current_version_id, document.version.version_id);
        assert.equal(conflict.effective_archive, null);
        await student.locator("#dialog [data-close]").last().click();
        await student.locator('.nav[data-page="dashboard"]').click();
        await student
          .locator(`.dashboard-grid .card`)
          .first()
          .locator(`[data-action="record:${document.id}"]`)
          .click();
        const conflictItem = student.locator(
          `[data-annual-issue="${issueId}"]`,
        );
        await conflictItem
          .getByText("说明本次申报对应哪份证明", { exact: true })
          .waitFor();
        for (const text of [date1, date2])
          await conflictItem.getByText(text, { exact: true }).waitFor();
        assert.equal(
          await conflictItem.getByRole("link", { name: /第 2 页/ }).count(),
          2,
        );
        await screenshot(student, "annual-student-conflicting-dates");
        await conflictItem
          .getByText("说明本次申报对应哪份证明", { exact: true })
          .click();
        const clarify = conflictItem.locator(
          '[data-annual-action="supplement"]',
        );
        const note = "请再核对编辑部提交记录第 2 页。";
        await clarify.locator("[name=note]").fill(note);
        await clarify
          .locator("[name=file_id]")
          .selectOption(document.originals[1].id);
        await clarify.locator("[name=page_number]").fill("2");
        const nextJob = await action(
          student,
          `/submissions/${document.id}/annual-review/supplement`,
          () => clarify.getByRole("button").click(),
          "POST",
          202,
        );
        await eventually(async () =>
          assert.equal(
            (await get(student, `/ai-jobs/${nextJob.id}`)).status,
            "succeeded",
          ),
        );
        const stillOpen = await state(student, document.id, "needs_evidence");
        assert.equal(stillOpen.current_version_id, document.version.version_id);
        const repeated = modelInputs
          .filter((input) => input.version_id === document.version.version_id)
          .at(-1);
        assert.deepEqual(repeated.clarifications, [
          {
            rule_id: issueId,
            file_id: document.originals[1].id,
            page_number: 2,
            statement: note,
            selected_source_ids: repeated.blocks
              .filter(
                (block) =>
                  block.file_id === document.originals[1].id &&
                  block.page_number === 2,
              )
              .map((block) => block.source_id),
          },
        ]);
        await display(student, "待补充证明");
        await noTodo(teacher, document.id);
        await noTodo(campusManager, document.id);
        await conflictItem
          .getByRole("button", { name: "修改报告或上传新证明" })
          .click();
        const edit = student.locator("#edit-form");
        await edit
          .locator("[name=summary]")
          .fill("新版已移除误附的另一份记录，以本次投稿通知书为准。");
        await edit
          .locator("#attached .file")
          .filter({ hasText: contradiction.name })
          .getByRole("button", { name: "移除关联" })
          .click();
        await edit.locator("[name=supplement_issue_id]").selectOption(issueId);
        await edit
          .locator("[name=supplement_note]")
          .fill("原来附上了另一份通知。请核对保留的投稿通知书第 2 页。");
        const corrected = await action(
          student,
          `/submissions/${document.id}/submit`,
          () => edit.getByRole("button", { name: "提交新版并复审" }).click(),
          "POST",
          202,
        );
        const archived = await state(student, document.id, "archived");
        assert.equal(
          archived.effective_archive.version_id,
          corrected.version_id,
        );
        assert.deepEqual(archived.effective_archive.snapshot.file_ids, [
          document.originals[0].id,
        ]);
        await display(student, "已归档");
        await noTodo(teacher, document.id);
        await noTodo(campusManager, document.id);
        await student.locator("#dialog [data-close]").last().click();
        continue;
      }
      await student.goto(origin + "/console.html");
      await student
        .locator("#records")
        .getByRole("button", { name: /^申诉/ })
        .click();
      const issue = student.locator(`[data-annual-issue="${issueId}"]`);
      await issue
        .getByText("对结果有异议，请老师处理", { exact: true })
        .click();
      const appeal = issue.locator('[data-annual-action="appeal"]');
      await appeal
        .locator("[name=note]")
        .fill("请人工核对编辑部通知与申报日期。");
      await action(
        student,
        `/submissions/${document.id}/annual-review/appeal`,
        () => appeal.getByRole("button").click(),
        "POST",
        200,
      );
      const disputed = await state(student, document.id, "disputed");
      await noTodo(observer, document.id);
      const observerRecord = await get(observer, `/submissions/${document.id}`);
      assert.equal(observerRecord.annual_review.can_decide, false);
      assert.deepEqual(observerRecord.annual_review.issues, []);
      const me = await get(observer, "/me");
      const forbidden = await observer.request.post(
        `${origin}${api}/submissions/${document.id}/annual-review/decision`,
        {
          headers: {
            "X-CSRF-Token": me.csrf_token,
            "Idempotency-Key": randomUUID(),
          },
          data: {
            issue_id: issueId,
            version_id: disputed.current_version_id,
            expected_lock_version: disputed.lock_version,
            outcome: "approved",
            opinion: "未获授权的裁定",
          },
        },
      );
      assert.match((await json(forbidden, 403)).detail, /没有争议项裁定权限/);
      const review = await disputedTeacher(teacher, document.id);
      const item = review.locator(`[data-annual-issue="${issueId}"]`);
      assert.equal(
        await review.locator('[data-annual-action="decision"]').count(),
        1,
      );
      assert.equal(
        await review
          .locator('[data-annual-issue="acknowledgement_present"]')
          .count(),
        0,
      );
      await item
        .getByText("请人工核对编辑部通知与申报日期。", { exact: false })
        .waitFor();
      await item.getByText(page1, { exact: true }).waitFor();
      await screenshot(teacher, "annual-teacher-appeal");
      const decision = item.locator('[data-annual-action="decision"]');
      assert.equal(await decision.locator("select").inputValue(), "");
      assert.equal(
        await decision.locator("select").evaluate((el) => el.checkValidity()),
        false,
      );
      assert.ok(
        !(await item.innerText()).includes("请提供记录投稿日期的通知书"),
      );
      await decision.locator("[name=outcome]").selectOption("returned");
      await decision.locator("[name=opinion]").fill(`合成裁定说明：${kind}`);
      await action(
        teacher,
        `/submissions/${document.id}/annual-review/decision`,
        () => decision.getByRole("button").click(),
        "POST",
        200,
      );
      await state(student, document.id, "returned");
      const section = await display(student, "已退回修改");
      await section
        .getByText(`合成裁定说明：${kind}`, { exact: true })
        .waitFor();
      await teacher.locator("#dialog [data-close]").last().click();
      await noTodo(teacher, document.id);
      await section.getByRole("button", { name: "按意见修改报告" }).click();
      const edit = student.locator("#edit-form");
      await edit
        .locator("[name=summary]")
        .fill("新版补充：已替换为含有投稿日期的通知书。");
      await edit.locator("[name=supplement_issue_id]").selectOption(issueId);
      await edit
        .locator("[name=supplement_note]")
        .fill("根据裁定补交投稿通知书。");
      await edit.getByRole("button", { name: "移除关联" }).click();
      await action(
        student,
        `/submissions/${document.id}/files`,
        () => edit.locator("#attachments").setInputFiles(replacement),
        "POST",
        201,
      );
      await edit.getByText(replacement.name, { exact: true }).waitFor();
      const revised = await action(
        student,
        `/submissions/${document.id}/submit`,
        () => edit.getByRole("button", { name: "提交新版并复审" }).click(),
        "POST",
        202,
      );
      const archive = await state(student, document.id, "archived");
      assert.equal(archive.effective_archive.version_id, revised.version_id);
      const request = modelInputs.find(
        (input) => input.version_id === revised.version_id,
      );
      assert.equal(
        request.clarifications[0].statement,
        "根据裁定补交投稿通知书。",
      );
      await noTodo(teacher, document.id);
    }
  },
);

controlledTest(
  "暂时故障继续原版本，持续故障进入运维队列，重放重试只归档一次",
  { timeout: 60_000 },
  async (t) => {
    const [student, manager, teacher, operator, campusOperator] =
      await Promise.all([
        login(t, "student1"),
        login(t, "manager", "/console.html"),
        login(t, "teacher"),
        login(t, "operator", "/console.html"),
        login(t, "operator", "/prototype/#settings"),
      ]);
    const recovering = await submit(student, manager, "恢复服务", [primary]);
    t.after(() => resumeRecovery?.());
    const retrying = await state(student, recovering.id, "retrying");
    const retryStatus = await display(student, "系统正在重试");
    await retryStatus.getByText(/无需重交/).waitFor();
    assert.equal(await retryStatus.locator("form").count(), 0);
    assert.equal(retrying.annual_review.job_id, recovering.version.ai_job_id);
    await noTodo(teacher, recovering.id);
    await eventually(() => assert.equal(typeof resumeRecovery, "function"));
    resumeRecovery();
    const archived = await state(student, recovering.id, "archived");
    assert.equal(archived.current_version_id, recovering.version.version_id);
    assert.equal(
      modelInputs.filter(
        (input) => input.version_id === recovering.version.version_id,
      ).length,
      2,
    );
    await display(student, "已归档");
    await noTodo(teacher, recovering.id);
    await student.locator("#dialog [data-close]").last().click();

    const persistent = await submit(student, manager, "持续故障", [primary]);
    const incident = await state(student, persistent.id, "operations");
    const section = await display(student, "技术运维处理中");
    await section.getByText(/无需重交/).waitFor();
    assert.equal(await section.locator("form").count(), 0);
    await noTodo(teacher, persistent.id);
    await operator.locator("#refresh").click();
    const jobSelector = `[data-annual-operation="${incident.annual_review.job_id}"]`;
    await operator
      .locator(jobSelector)
      .getByText(/已尝试 3 次/)
      .waitFor();
    await campusOperator
      .getByRole("button", { name: "刷新状态", exact: true })
      .click();
    const job = campusOperator.locator(jobSelector);
    await job.getByText(/已尝试 3 次/).waitFor();
    await screenshot(campusOperator, "annual-operator-incident");
    failedVersions.add(persistent.version.version_id);
    const endpoint = `/annual-review/operations/${incident.annual_review.job_id}/retry`;
    const [response] = await Promise.all([
      campusOperator.waitForResponse(
        (item) =>
          item.url().endsWith(endpoint) && item.request().method() === "POST",
      ),
      job.getByRole("button", { name: "重新排队" }).click(),
    ]);
    assert.ok(response.ok(), await response.text());
    const first = await response.json();
    const headers = await response.request().allHeaders();
    const replay = await campusOperator.request.post(origin + api + endpoint, {
      headers: {
        "X-CSRF-Token": headers["x-csrf-token"],
        "Idempotency-Key": headers["idempotency-key"],
      },
    });
    assert.deepEqual(await json(replay, response.status()), first);
    const result = await state(student, persistent.id, "archived");
    assert.equal(result.decisions.length, 1);
    assert.equal(
      result.effective_archive.version_id,
      persistent.version.version_id,
    );
    assert.equal(result.versions.length, 1);
    await job.waitFor({ state: "detached" });
    await display(student, "已归档");
    await noTodo(teacher, persistent.id);
  },
);

controlledTest(
  "V2 先提交、V1 后返回，历史可查且下载原件与 V2 逐字节一致",
  { timeout: 45_000 },
  async (t) => {
    const [student, manager, teacher] = await Promise.all([
      login(t, "student1"),
      login(t, "manager", "/console.html"),
      login(t, "teacher"),
    ]);
    const document = await submit(student, manager, "旧版等待", [primary]);
    t.after(() => release?.());
    await eventually(() => assert.equal(blocked, document.version.version_id));
    await display(student, "系统审核中");
    await student
      .locator("[data-annual-review]")
      .getByRole("button", { name: "修改报告或上传新证明" })
      .click();
    const edit = student.locator("#edit-form");
    await edit.locator("[name=summary]").fill("新版附件已更换，核对冻结版本。");
    await edit.getByRole("button", { name: "移除关联" }).click();
    const file = await action(
      student,
      `/submissions/${document.id}/files`,
      () => edit.locator("#attachments").setInputFiles(replacement),
      "POST",
      201,
    );
    await edit.getByText(replacement.name, { exact: true }).waitFor();
    const revised = await action(
      student,
      `/submissions/${document.id}/submit`,
      () => edit.getByRole("button", { name: "提交新版并复审" }).click(),
      "POST",
      202,
    );
    assert.notEqual(revised.version_id, document.version.version_id);
    assert.equal(
      (await state(student, document.id, "reviewing")).current_version_id,
      revised.version_id,
    );
    release();
    const archive = await state(student, document.id, "archived");
    assert.equal(archive.versions.length, 2);
    assert.deepEqual(archive.versions[0].snapshot.file_ids, [
      document.originals[0].id,
    ]);
    assert.deepEqual(archive.effective_archive.snapshot.file_ids, [file.id]);
    assert.equal(archive.effective_archive.version_id, revised.version_id);
    assert.equal(archive.decisions.length, 1);
    const section = await display(student, "已归档");
    await section.getByText(/历史审核 · 第 1 次提交/).click();
    await section.getByText("未找到投稿日期。", { exact: true }).waitFor();
    const oldJob = await get(student, `/ai-jobs/${document.version.ai_job_id}`);
    assert.equal(oldJob.historical_only, true);
    await student.locator("#dialog [data-close]").last().click();
    await openSidebarPage(student, "archives");
    await student
      .locator(`.table-wrap [data-action="record:${document.id}"]`)
      .click();
    await student
      .locator("#dialog")
      .getByText(/有效认定 · 第 2 次提交/)
      .waitFor();
    await screenshot(student, "annual-version-archive");
    const [download] = await Promise.all([
      student.waitForEvent("download"),
      student
        .locator("#dialog .file")
        .filter({ hasText: replacement.name })
        .getByRole("button", { name: "下载原件" })
        .click(),
    ]);
    assert.deepEqual(await readFile(await download.path()), replacement.buffer);
    await noTodo(teacher, document.id);
  },
);

test(
  "离开后跨入口查看审核通知，已读保留待补正，旧通知打开重交版本",
  { skip: !!(nativeUrl || campusRun), timeout: 60_000 },
  async (t) => {
    const student = await login(t, "student2", "/console.html");
    student.setDefaultTimeout(10_000);
    const { id } = await action(
      student,
      "/submissions",
      () => student.locator("#createPaper").click(),
      "POST",
      201,
    );
    const endpoint = "/submissions/" + id;
    const form = student.locator("#draftForm");
    await form.locator("[name=title]").fill(paperTitle);
    await form.locator("[name=publication_status]").selectOption("submitted");
    await form.locator("[name=submission_date]").fill("2026-05-18");
    await form.locator("[name=contribution]").fill("参与实验");
    await action(
      student,
      endpoint + "/files",
      () =>
        form
          .locator("input[type=file]")
          .setInputFiles(
            pdf(
              "贡献说明.pdf",
              "Contribution: experimental design and analysis",
              date1,
            ),
          ),
      "POST",
      201,
    );
    await form.locator("a").waitFor();
    const submit = () =>
      action(
        student,
        endpoint + "/submit",
        () => form.getByRole("button", { name: "确认并正式提交" }).click(),
        "POST",
        202,
      );
    const detail = student.locator("#detail");
    const technicalActions =
      /启动或重新审核|取消本次审核|查看服务状态|重新初审本次提交的材料|取消本次初审/;
    async function checkStudentActions(panel) {
      assert.equal(
        await panel
          .getByRole("button", { name: technicalActions, includeHidden: true })
          .count(),
        0,
      );
    }
    let releasePaper;
    allowPaperReview = new Promise((resolve) => {
      releasePaper = resolve;
    });
    try {
      await submit();
      await detail.getByText(/第 1 次提交.*可以随时离开/).waitFor();
      await checkStudentActions(detail);
      await student.goto("about:blank");
    } finally {
      releasePaper();
    }
    await eventually(async () => {
      const data = await get(student, endpoint);
      assert.equal(data.status, "returned");
    });

    await student.goto(origin + "/prototype/");
    const todo = student
      .getByRole("row")
      .filter({ has: student.locator(`[data-action="record:${id}"]`) });
    await todo.getByText("待补正").waitFor();
    const notices = student
      .locator(".review-notice-row")
      .filter({ hasText: paperTitle });
    const returned = notices.filter({ hasText: "已退回" });
    await returned.getByText("未读").waitFor();
    assert.match(await returned.innerText(), /第 1 次提交/);
    await returned.getByRole("button", { name: /标为已读/ }).click();
    const dialog = student.locator("#dialog");
    await dialog
      .getByText(/请补充本人贡献/)
      .first()
      .waitFor();
    await checkStudentActions(dialog);
    await student.reload();
    await returned.getByRole("button", { name: /查看对应材料/ }).waitFor();
    assert.doesNotMatch(await returned.innerText(), /未读/);
    await todo.getByText("待补正").waitFor();

    await student.goto(origin + "/console.html");
    const corrections = student.locator('[data-section="pending-corrections"]');
    await corrections.getByText(paperTitle).waitFor();
    const toggle = student.locator("#notifToggle");
    await toggle.click();
    const panel = student.getByRole("region", { name: "审核消息通知" });
    const cards = panel.getByRole("button").filter({ hasText: paperTitle });
    const oldCard = cards.filter({ hasText: "退回补正" });
    await oldCard.getByText("去补正", { exact: false }).waitFor();
    assert.doesNotMatch(await panel.innerText(), /条未读/);
    await oldCard.click();
    await detail
      .getByText("请补充本人贡献", { exact: false })
      .first()
      .waitFor();
    await checkStudentActions(detail);
    await form.locator("[name=contribution]").fill(revisedContribution);
    await action(
      student,
      endpoint + "/draft",
      () => form.getByRole("button", { name: "保存草稿" }).click(),
      "PATCH",
    );
    await student.reload();
    const record = student
      .locator("#records button")
      .filter({ hasText: paperTitle });
    await record.getByText(/待补正/).waitFor();
    await corrections.getByRole("button", { name: "去补正" }).click();
    assert.equal(
      await form.locator("[name=contribution]").inputValue(),
      revisedContribution,
    );
    await submit();
    await detail
      .getByText(/第 2 次提交.*完成归档/)
      .waitFor({ timeout: 20_000 });
    assert.equal(await corrections.count(), 0);
    await toggle.getByText("1", { exact: true }).waitFor();
    await student.reload();
    await toggle.click();
    await panel.getByText(/1 条未读/).waitFor();
    assert.match(
      await oldCard.innerText(),
      /旧通知[\s\S]*已更新至\s*第 2 次提交.*已归档/,
    );
    await oldCard.click();
    await detail.getByText(/第 2 次提交.*完成归档/).waitFor();
    await checkStudentActions(detail);

    await student.goto(origin + "/prototype/");
    const archived = notices.filter({ hasText: "审核通过并已归档" });
    await archived.getByText("未读").waitFor();
    assert.match(await archived.innerText(), /第 2 次提交/);
    assert.match(await returned.innerText(), /历史通知.*第 2 次提交.*已归档/);
    assert.equal(await todo.getByText("待补正").count(), 0);
    await returned.getByRole("button").click();
    await dialog.getByText(/有效认定 · 第 2 次提交/).waitFor();
    await dialog
      .getByText(revisedContribution, { exact: true })
      .first()
      .waitFor();
    await checkStudentActions(dialog);

    await student.goto(origin + "/console.html");
    await toggle.click();
    await cards
      .filter({ hasText: "第 2 次提交" })
      .filter({ hasNotText: "旧通知" })
      .click();
    await detail.getByText(/第 2 次提交.*完成归档/).waitFor();
    await student.goto(origin + "/prototype/#alerts");
    const messages = student
      .getByRole("article")
      .filter({ hasText: paperTitle });
    await messages
      .filter({ hasText: "审核通过并已归档" })
      .getByText("已读", { exact: true })
      .waitFor();
  },
);
