const { openSidebarPage } = require("./open-sidebar-page.cjs");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { mkdir, readFile } = require("node:fs/promises");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { before, after, test } = require("node:test");
const { chromium } = require("playwright");

const backend = path.resolve(__dirname, "../../../backend");
const attachment = path.join(__dirname, "workflow-fixture.pdf");
const evidence =
  process.env.VISUAL_ACCEPTANCE_DIR || "/tmp/ig-stage3-correction";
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
    server = spawn(
      python,
      [path.join(__dirname, "targeted_correction_server.py")],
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
    if (evidence) await mkdir(evidence, { recursive: true });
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
  }
});

async function login(t, username) {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
  });
  t.after(() => page.close());
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(origin + "/prototype/");
  const form = page.locator("#auth-form");
  await form.locator("[name=username]").fill(username);
  await form.locator("input[type=password]").fill(credentials[username]);
  await form.locator("button").click();
  await page.locator(".campus-masthead").waitFor();
  return page;
}

async function write(page, endpoint, method, trigger, status) {
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) => r.url().endsWith(endpoint) && r.request().method() === method,
      { timeout: 10_000 },
    ),
    trigger(),
  ]);
  assert.equal(response.status(), status, await response.text());
  return response.json();
}

async function record(page, id) {
  const response = await page.request.get(`${origin}/api/v1/submissions/${id}`);
  assert.equal(response.status(), 200, await response.text());
  return response.json();
}

async function fill(form, fields) {
  for (const [name, value] of Object.entries(fields)) {
    const input = form.locator(`[name=${name}]`);
    if (await input.evaluate((node) => node.tagName === "SELECT"))
      await input.selectOption(value);
    else await input.fill(value);
  }
}

async function createAchievement(page, section, action) {
  await openSidebarPage(page, section);
  await page.locator(`[data-action=${action}]`).click();
  const { id } = await write(
    page,
    "/submissions",
    "POST",
    () => page.locator("#modal-form button.primary").click(),
    201,
  );
  await page.locator("#edit-form").waitFor();
  return id;
}

async function pdf(name) {
  return {
    name,
    mimeType: "application/pdf",
    buffer: Buffer.concat([
      await readFile(attachment),
      Buffer.from("\n% " + name),
    ]),
  };
}

async function upload(page, id, name, role) {
  const file = await write(
    page,
    `/${id}/files`,
    "POST",
    async () => page.locator("#attachments").setInputFiles(await pdf(name)),
    201,
  );
  await page
    .locator(`#attached select[data-role="${file.id}"]`)
    .selectOption(role);
  return file.id;
}

async function capture(page, name) {
  await page.screenshot({ path: path.join(evidence, name + ".png") });
}

async function prepare(t, title, status = "returned") {
  const page = await login(t, "student1");
  page.setDefaultTimeout(6000);
  const id = await createAchievement(page, "papers", "new-paper");
  const form = page.locator("#edit-form");
  const fields = {
    title,
    publication_status: "published",
    publication_date: "2026-04-06",
    journal: "合成期刊",
    authors: "演示学生一\n合成合作者",
    author_order: "1",
    author_identity: "first_author",
    doi: "10.1234/innograd." + id,
    article_url: "https://example.invalid/paper",
    contribution: "完成实验设计与统计分析",
  };
  await fill(form, fields);
  const fulltext = await upload(page, id, "论文全文.pdf", "paper_fulltext");
  const original =
    status === "archived"
      ? null
      : await upload(page, id, "未签字证明.pdf", "contribution_proof");
  await write(
    page,
    `/${id}/submit`,
    "POST",
    () => form.locator("[value=submit]").click(),
    202,
  );
  let first = await record(page, id);
  for (let i = 0; i < 40 && first.status !== status; i++) {
    await new Promise((resolve) => setTimeout(resolve, 200));
    first = await record(page, id);
  }
  assert.equal(first.status, status, JSON.stringify(first.ai_jobs));
  const v1 = first.versions[0];
  const dialog = page.locator("#dialog");
  await page.goto(origin + "/prototype/");
  if (status === "archived") await openSidebarPage(page, "papers");
  await page.locator(`main [data-action="record:${id}"]`).first().click();
  return { page, id, form, fields, fulltext, original, first, v1, dialog };
}

test("无法定位到附件时仍可打开完整表单", async (t) => {
  const { dialog, form, fields, page } = await prepare(t, "表单审核的实验研究");
  await dialog
    .locator(".review-finding")
    .filter({ hasText: "请核对论文作者顺序" })
    .waitFor();
  await dialog.getByRole("button", { name: /打开完整编辑页|编辑材料/ }).click();
  await form.waitFor();
  for (const [name, value] of Object.entries(fields))
    assert.equal(await form.locator(`[name=${name}]`).inputValue(), value);
  await capture(page, "fallback");
});

test("已归档论文通过更新成果进展补交证明，工作稿保留原认定", async (t) => {
  const { dialog, form, page, id, first } = await prepare(
    t,
    "已归档实验研究",
    "archived",
  );
  assert.ok(first.effective_archive);
  await dialog.getByRole("button", { name: "更新成果进展" }).click();
  await dialog.locator("[name=reason]").fill("补充已签字的本人贡献证明");
  await dialog.locator("#modal-form button.primary").click();
  await form.waitFor();
  const proof = await upload(page, id, "补交证明.pdf", "contribution_proof");
  await write(
    page,
    `/${id}/draft`,
    "PATCH",
    () => form.locator("[value=draft]").click(),
    200,
  );
  const saved = await record(page, id);
  assert.equal(saved.draft.file_roles[proof], "contribution_proof");
  assert.deepEqual(saved.effective_archive, first.effective_archive);
  await dialog.waitFor({ state: "hidden" });
  await openSidebarPage(page, "papers");
  await page.locator(`main [data-action="record:${id}"]`).first().click();
  await dialog.getByText(/有效认定 · 第 1 次提交/).waitFor();
  await capture(page, "archived");
  await dialog.getByRole("button", { name: "编辑材料" }).click();
  await form.locator("[value=submit]").click();
  const panel = dialog.getByRole("region", { name: "提交前核对" });
  await panel.getByText(/原有效归档（第 1 次提交）/).waitFor();
  await write(
    page,
    `/${id}/submit`,
    "POST",
    () => panel.getByRole("button", { name: "确认无误并提交新版本" }).click(),
    202,
  );
  const pending = await record(page, id);
  assert.equal(pending.versions.length, 2);
  assert.equal(pending.status, "pending_review");
  assert.deepEqual(pending.effective_archive, first.effective_archive);
});

test("论文退回后从审核意见替换本人贡献证明，保存重开并提交 V2", async (t) => {
  const { page, id, form, fields, fulltext, original, first, v1, dialog } =
    await prepare(t, "多源数据融合的实验研究");
  const opinion = "本人贡献证明缺少导师签字";
  const finding = dialog
    .locator(".review-finding")
    .filter({ hasText: opinion });
  await finding.scrollIntoViewIfNeeded();
  await capture(page, "01-opinion");
  await finding.getByRole("button", { name: /替换.*本人贡献证明/ }).click();
  const target = form.getByRole("region", { name: "指定附件补正定位" });
  const replace = target.getByRole("button", { name: /替换.*本人贡献证明/ });
  await form.waitFor();
  await capture(page, "02-editor");
  await replace.waitFor();
  assert.match(await target.innerText(), /未签字证明.pdf/);
  assert.ok(
    await replace.evaluate((el) => {
      const rect = el.getBoundingClientRect();
      return rect.top >= 0 && rect.bottom <= innerHeight;
    }),
  );

  const replacement = await write(
    page,
    `/${id}/files`,
    "POST",
    async () => {
      const chooser = page.waitForEvent("filechooser");
      await replace.click();
      await (await chooser).setFiles(await pdf("已签字证明.pdf"));
    },
    201,
  );
  await form.getByText("已签字证明.pdf", { exact: true }).first().waitFor();
  await write(
    page,
    `/${id}/draft`,
    "PATCH",
    () => form.locator("[value=draft]").click(),
    200,
  );
  await dialog.waitFor({ state: "hidden" });
  const saved = await record(page, id);
  const roles = {
    [fulltext]: "paper_fulltext",
    [replacement.id]: "contribution_proof",
  };
  assert.deepEqual(saved.draft.file_roles, roles);
  assert.deepEqual(
    saved.draft.file_ids.toSorted(),
    [fulltext, replacement.id].toSorted(),
  );
  assert.deepEqual(saved.draft.form, first.draft.form);
  await page.reload();
  await openSidebarPage(page, "papers");
  await page.locator(`main [data-action="record:${id}"]`).first().click();
  await dialog.getByRole("button", { name: /打开完整编辑页|编辑材料/ }).click();
  for (const [name, value] of Object.entries(fields))
    assert.equal(await form.locator(`[name=${name}]`).inputValue(), value);
  await form.locator("#attached").getByText("已签字证明.pdf").waitFor();
  await form.locator("#attached").getByText("论文全文.pdf").waitFor();
  const summary = form.getByRole("region", {
    name: "原审核意见与本次修改核对",
  });
  await summary.scrollIntoViewIfNeeded();
  const changes = await summary.innerText();
  assert.ok(changes.includes(opinion));
  assert.match(changes, /替换附件.*未签字证明\.pdf.*已签字证明\.pdf/);
  await capture(page, "03-changes");
  await form.locator("[value=submit]").click();
  const panel = dialog.getByRole("region", { name: "提交前核对" });
  await panel.scrollIntoViewIfNeeded();
  const confirmation = await panel.innerText();
  assert.match(confirmation, /请替换为已签字的本人贡献证明/);
  assert.match(confirmation, /替换附件.*未签字证明\.pdf.*已签字证明\.pdf/);
  assert.equal((await record(page, id)).versions.length, 1);
  await capture(page, "03-confirm");
  await write(
    page,
    `/${id}/submit`,
    "POST",
    () => panel.getByRole("button", { name: "确认无误并提交新版本" }).click(),
    202,
  );
  await dialog.getByText(/已正式提交（第 2 次提交）/).scrollIntoViewIfNeeded();
  const final = await record(page, id);
  assert.equal(final.versions.length, 2);
  assert.deepEqual(final.versions[0], v1);
  assert.equal(v1.snapshot.file_roles[original], "contribution_proof");
  assert.deepEqual(final.versions[1].snapshot.file_roles, roles);
  assert.deepEqual(final.versions[1].snapshot.form, v1.snapshot.form);
  await capture(page, "04-resubmitted");
  await dialog.getByText(/第 1 次提交的材料/).click();
  await dialog
    .getByRole("button", { name: /未签字证明.pdf/ })
    .scrollIntoViewIfNeeded();
  const download = await page.request.get(
    `${origin}/api/v1/files/${original}/download`,
  );
  assert.equal(download.status(), 200);
  assert.deepEqual(await download.body(), (await pdf("未签字证明.pdf")).buffer);
  await capture(page, "05-original");
  for (const text of [changes, confirmation]) {
    assert.doesNotMatch(text, /修改字段|新增附件|移除附件/);
  }
});
