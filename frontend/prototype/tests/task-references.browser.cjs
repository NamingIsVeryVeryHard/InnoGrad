const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { mkdir, mkdtemp, rm } = require("node:fs/promises");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { before, after, test } = require("node:test");
const { chromium } = require("playwright");

const backend = path.resolve(__dirname, "../../../backend");

const { tmpdir } = require("node:os");
let build;
const attachment = path.join(__dirname, "workflow-fixture.pdf");
const evidence =
  process.env.VISUAL_ACCEPTANCE_DIR || "/tmp/ig-stage3-references";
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
    build = await mkdtemp(path.join(tmpdir(), "ig-reference-build-"));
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
    server = spawn(
      python,
      [path.join(__dirname, "task_references_server.py"), build],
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
    await mkdir(evidence, { recursive: true });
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

async function login(t, username, section) {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
  });
  t.after(() => page.close());
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(origin + "/prototype/#" + section);
  const form = page.locator("#auth-form");
  await form.locator("[name=username]").fill(username);
  await form.locator("input[type=password]").fill(credentials[username]);
  await form.locator("button").click();
  await page.locator(".campus-masthead").waitFor();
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

async function record(page, id) {
  const response = await page.request.get(`${origin}/api/v1/submissions/${id}`);
  assert.equal(response.status(), 200, await response.text());
  return response.json();
}

async function capture(page, name) {
  await page.screenshot({ path: path.join(evidence, name + ".png") });
}

async function publish(t, kind) {
  const annual = kind === "annual";
  const section = annual ? "tasks" : kind;
  const manager = await login(t, "manager", section);
  await manager
    .locator(
      annual ? '[data-action="new-task"]' : `[data-action="new-task:${kind}"]`,
    )
    .first()
    .click();
  const form = manager.locator("#modal-form");
  await form.locator("[name=title]").fill("合成成果引用 " + kind);
  await form.locator("[name=period]").fill("2026");
  await form.locator("[name=deadline]").fill("2099-12-31");
  await form.locator("[name=rule_id]").selectOption(kind + "-1");
  await form
    .locator("label")
    .filter({ hasText: "演示学生一" })
    .locator("[name=student_ids]")
    .check();
  const kinds = kind === "midterm" ? ["paper", "competition"] : ["paper"];
  const choices = form.locator("[name=reference_kinds]");
  assert.ok(await choices.count(), "发布表单缺少 reference_kinds");
  for (const choice of await choices.all())
    await choice.setChecked(kinds.includes(await choice.inputValue()));
  if (annual) {
    await form.locator("[name=reference_start]").fill("2026-01-01");
    await form.locator("[name=reference_end]").fill("2026-12-31");
  }
  await capture(manager, kind + "-publish");
  const task = await expectResponse(
    manager,
    "/cultivation-tasks",
    "POST",
    () => form.locator("button.primary").click(),
    201,
  );
  const page = await login(t, "student1", section);
  if (annual)
    await page.locator(`[data-action="task:${task.id}"]`).first().click();
  return { page, task, kinds, dialog: page.locator("#dialog") };
}

async function start(t, kind) {
  const { page, task, kinds, dialog } = await publish(t, kind);
  const [submission, options] = await Promise.all([
    expectResponse(
      page,
      "/submissions",
      "POST",
      () => page.locator(`[data-action="start-task:${task.id}"]`).click(),
      201,
    ),
    expectResponse(page, "/reference-options", "GET", null, 200),
  ]);
  assert.deepEqual([...options.kinds].sort(), [...kinds].sort());
  if (kind === "annual") {
    assert.equal(options.start, "2026-01-01");
    assert.equal(options.end, "2026-12-31");
  }
  await dialog.locator("[name=reference_ids]").first().waitFor();
  await dialog.locator(".ref-panel").scrollIntoViewIfNeeded();
  await capture(page, kind + "-options");
  return { page, dialog, task, options, submission };
}

test("首次匹配失败时保存草稿，重开自动勾选并保留主动取消", async (t) => {
  const { page, task, dialog } = await publish(t, "annual");
  await page.route(
    "**/reference-options",
    (route) => route.fulfill({ status: 503, json: { detail: "暂时无法匹配" } }),
    { times: 1 },
  );
  const submission = await expectResponse(
    page,
    "/submissions",
    "POST",
    () => page.locator(`[data-action="start-task:${task.id}"]`).click(),
    201,
  );
  await dialog
    .locator(".ref-panel")
    .getByRole("status")
    .filter({ hasText: /加载失败/ })
    .waitFor();
  await dialog.locator("[name=title]").fill("匹配失败时保存的报告");
  await dialog.locator(".ref-panel").scrollIntoViewIfNeeded();
  await capture(page, "annual-options-failed");
  const papers = dialog.locator("[name=reference_ids]");
  async function saveAndReopen() {
    const [request] = await Promise.all([
      page.waitForRequest(
        (r) =>
          r.url().endsWith(`/submissions/${submission.id}/draft`) &&
          r.method() === "PATCH",
      ),
      expectResponse(
        page,
        "/draft",
        "PATCH",
        () => dialog.locator("[value=draft]").click(),
        200,
      ),
    ]);
    await dialog.waitFor({ state: "hidden" });
    await page.reload();
    await page.locator(`[data-action="task:${task.id}"]`).first().click();
    await dialog.locator(`[data-action="record:${submission.id}"]`).click();
    await dialog.locator(`[data-action="edit:${submission.id}"]`).click();
    await papers.nth(1).waitFor();
    await dialog.locator(".ref-panel").scrollIntoViewIfNeeded();
    return request.postDataJSON();
  }
  const first = await saveAndReopen();
  await capture(page, "annual-options-recovered");
  assert.notDeepEqual(first.reference_ids, [], "匹配失败时误发空选择");
  assert.equal(await papers.count(), 2);
  assert.equal(await dialog.locator("[name=reference_ids]:checked").count(), 2);
  for (const paper of await papers.all()) await paper.uncheck();
  const second = await saveAndReopen();
  await capture(page, "annual-options-cleared");
  assert.deepEqual(second.reference_ids, []);
  assert.equal(await dialog.locator("[name=reference_ids]:checked").count(), 0);
});

test("旧年度报告引用不在当前匹配列表时保存仍会保留", async (t) => {
  const { page, dialog, task, options, submission } = await start(t, "annual");
  const legacyId = options.selected_ids[0];
  assert.ok(legacyId);
  for (const checkbox of await dialog
    .locator("[name=reference_ids]:checked")
    .all()) {
    if ((await checkbox.inputValue()) !== legacyId) await checkbox.uncheck();
  }
  await dialog.locator("[name=summary]").fill("保留历史引用");
  await expectResponse(
    page,
    "/draft",
    "PATCH",
    () => dialog.locator("[value=draft]").click(),
    200,
  );
  await dialog.waitFor({ state: "hidden" });
  await page.route("**/reference-options", (route) =>
    route.fulfill({
      status: 200,
      json: {
        kinds: ["paper"],
        start: "2026-01-01",
        end: "2026-12-31",
        eligible: [],
        corrections: [],
        selected_ids: [],
      },
    }),
  );
  await page.reload();
  await page.locator(`[data-action="task:${task.id}"]`).first().click();
  await dialog.locator(`[data-action="record:${submission.id}"]`).click();
  await dialog.locator(`[data-action="edit:${submission.id}"]`).click();
  await dialog.getByText(/已匹配 0 项/).waitFor();
  await expectResponse(
    page,
    "/draft",
    "PATCH",
    () => dialog.locator("[value=draft]").click(),
    200,
  );
  const saved = await record(page, submission.id);
  assert.deepEqual(saved.draft.reference_ids, [legacyId]);
});

test("年度按日期自动勾选，排除后重开并冻结归档版本", async (t) => {
  const { page, dialog, task, options, submission } = await start(t, "annual");
  assert.equal(
    await dialog.locator("[name=title]").getAttribute("required"),
    null,
  );
  assert.equal(
    await dialog.locator("[name=summary]").getAttribute("required"),
    "",
  );
  const paper = (title) =>
    dialog
      .locator("label")
      .filter({ hasText: title })
      .locator("[name=reference_ids]");
  const keep = paper("合成论文甲"),
    exclude = paper("合成论文乙");
  assert.equal(await dialog.locator("[name=reference_ids]").count(), 2);
  assert.ok(await keep.isChecked());
  assert.ok(await exclude.isChecked());
  const id = await keep.inputValue();
  assert.deepEqual(
    options.selected_ids.sort(),
    [id, await exclude.inputValue()].sort(),
  );
  await dialog.getByRole("button", { name: "查看来源：合成论文甲" }).click();
  const preview = dialog.getByRole("region", { name: "引用来源详情" });
  await preview.getByText("合成期刊").waitFor();
  assert.match(await preview.innerText(), /第 1 次提交/);
  await preview.scrollIntoViewIfNeeded();
  await capture(page, "annual-source");
  await preview.getByRole("button", { name: "关闭来源核对" }).click();
  const pending = dialog
    .locator(".ref-row")
    .filter({ hasText: "发表时间待核论文" });
  await pending.getByText(/申请更正.*刷新匹配/).waitFor();
  assert.equal(await pending.locator("input, [data-ref-correct]").count(), 0);
  await pending.getByRole("button", { name: /查看来源/ }).click();
  await preview.getByText("发表时间待核实").waitFor();
  assert.doesNotMatch(await preview.innerText(), /2026-05-10/);
  await preview.getByRole("button", { name: "关闭来源核对" }).click();
  await exclude.uncheck();
  await dialog.locator("[name=title]").fill("");
  await dialog.locator("[name=summary]").fill("完成实验");
  await dialog.locator("[name=plan]").fill("继续验证");
  await expectResponse(
    page,
    "/files",
    "POST",
    () => dialog.locator("#attachments").setInputFiles(attachment),
    201,
  );
  await dialog.locator("#attached select").selectOption("other_proof");
  await expectResponse(
    page,
    "/draft",
    "PATCH",
    () => dialog.locator("[value=draft]").click(),
    200,
  );
  await dialog.waitFor({ state: "hidden" });
  await page.reload();
  await page.locator(`[data-action="task:${task.id}"]`).first().click();
  await dialog.locator(`[data-action="record:${submission.id}"]`).click();
  await dialog.locator(`[data-action="edit:${submission.id}"]`).click();
  assert.equal(await dialog.locator("[name=title]").inputValue(), "");
  assert.ok(await keep.isChecked());
  assert.equal(await exclude.isChecked(), false);
  await keep.scrollIntoViewIfNeeded();
  await capture(page, "annual-reopened");
  const source = await record(page, id);
  await expectResponse(
    page,
    "/submit",
    "POST",
    () => dialog.locator("[value=submit]").click(),
    202,
  );
  const frozen = (await record(page, submission.id)).versions[0].snapshot
    .references;
  assert.deepEqual(
    frozen.map((r) => [r.submission_id, r.version_id, r.recognition]),
    [[id, source.current_version_id, "archived"]],
  );
  await page.reload();
  await page.locator(`[data-action="task:${task.id}"]`).first().click();
  await dialog.locator(`[data-action="record:${submission.id}"]`).click();
  const fixed = dialog
    .getByRole("button", { name: "查看来源：合成论文甲" })
    .first();
  await fixed.waitFor();
  assert.equal(
    await dialog.getByRole("button", { name: "查看来源：合成论文乙" }).count(),
    0,
  );
  await fixed.scrollIntoViewIfNeeded();
  await capture(page, "annual-frozen");
  const v1 = source.versions.find((v) => v.id === source.current_version_id);
  const form = {
    ...v1.snapshot.form,
    title: "新版论文甲",
    journal: "新版期刊",
  };
  const v2 = {
    ...v1,
    id: crypto.randomUUID(),
    number: 2,
    snapshot: { ...v1.snapshot, form },
  };
  await page.route(`**/api/v1/submissions/${id}`, (route) =>
    route.fulfill({
      json: {
        ...source,
        current_version_id: v2.id,
        draft: { ...source.draft, form },
        versions: [v1, v2],
      },
    }),
  );
  await fixed.click();
  const sourceContent = dialog
    .getByText(/合成期刊|新版期刊|新版论文甲/)
    .filter({ visible: true })
    .first();
  try {
    await sourceContent.scrollIntoViewIfNeeded();
  } finally {
    await capture(page, "annual-frozen-source");
  }
  const details = await dialog.innerText();
  assert.match(details, /合成论文甲/);
  assert.match(details, /第 1 次提交/);
  assert.match(details, /合成期刊/);
  assert.doesNotMatch(details, /新版论文甲|新版期刊/);
});

test("奖学金可从待补正列表进入论文", async (t) => {
  const { page, dialog, options } = await start(t, "scholarship");
  assert.deepEqual(options.corrections.map((row) => row.title).sort(), [
    "发表时间待核论文",
    "待补正论文",
  ]);
  assert.equal(
    await dialog
      .getByRole("button", { name: "去补正：发表时间待核论文" })
      .count(),
    0,
  );
  await dialog
    .getByRole("button", { name: "去补正：待补正论文" })
    .scrollIntoViewIfNeeded();
  await capture(page, "scholarship-pending");
  await dialog
    .getByText(/待补正论文/)
    .first()
    .waitFor();
  await dialog.getByRole("button", { name: "去补正：待补正论文" }).click();
  assert.equal(
    await page.locator("#edit-form [name=title]").inputValue(),
    "待补正论文",
  );
  await capture(page, "scholarship-correction");
});

test("中期显示缺少的竞赛成果，刷新保留输入和排除项", async (t) => {
  const { page, dialog } = await start(t, "midterm");
  await dialog
    .getByText(/缺.*竞赛|竞赛.*(缺|暂无|未归档)/)
    .first()
    .waitFor();
  const summary = dialog.locator("[name=summary]");
  const plan = dialog.locator("[name=plan]");
  await summary.fill("刷新前研究进展");
  await plan.fill("下一阶段实验");
  const paper = dialog
    .locator("label")
    .filter({ hasText: "合成论文甲" })
    .locator("[name=reference_ids]");
  await paper.uncheck();
  await expectResponse(
    page,
    "/reference-options",
    "GET",
    () => dialog.getByRole("button", { name: "刷新匹配" }).click(),
    200,
  );
  await dialog.getByText(/已刷新匹配/).waitFor();
  assert.equal(await summary.inputValue(), "刷新前研究进展");
  assert.equal(await plan.inputValue(), "下一阶段实验");
  assert.equal(await paper.isChecked(), false);
  await capture(page, "midterm-refreshed");
});
