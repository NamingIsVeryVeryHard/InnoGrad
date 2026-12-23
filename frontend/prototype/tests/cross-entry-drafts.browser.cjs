const { openSidebarPage } = require("./open-sidebar-page.cjs");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { mkdir, readFile } = require("node:fs/promises");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { before, after, test } = require("node:test");
const { chromium } = require("playwright");
const { expect } = require("playwright/test");

const backend = path.resolve(__dirname, "../../../backend");
const attachment = path.join(__dirname, "workflow-fixture.pdf");
const evidence = process.env.VISUAL_ACCEPTANCE_DIR;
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
    server = spawn(python, [path.join(__dirname, "cross_entry_server.py")], {
      cwd: backend,
      stdio: ["ignore", "pipe", "inherit"],
    });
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

async function login(t, username, entry = "/prototype/") {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
  });
  t.after(() => page.close());
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(origin + entry);
  const form = page.locator(
    entry === "/console.html" ? "#loginForm" : "#auth-form",
  );
  await form.locator("[name=username]").fill(username);
  await form.locator("input[type=password]").fill(credentials[username]);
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

test("根地址保留查询参数和页面定位，进入合并版校园工作台", async (t) => {
  const page = await login(t, "student1", "/?from=home#papers");
  const url = new URL(page.url());
  assert.equal(url.pathname, "/prototype/");
  assert.equal(url.searchParams.get("from"), "home");
  assert.equal(url.hash, "#papers");
  await page
    .locator(
      '.sidebar [data-group="achievements"][open] [data-page="papers"][aria-current="page"]',
    )
    .waitFor();
  assert.match(
    await page.locator(".campus-crumbs").innerText(),
    /成果管理.*论文成果/s,
  );
  await page.locator('.sidebar [data-group="training"] summary').click();
  await page.locator('.sidebar [data-page="tasks"]').click();
  await page
    .locator('.sidebar [data-page="tasks"][aria-current="page"]')
    .waitFor();
  assert.match(
    await page.locator(".campus-crumbs").innerText(),
    /培养管理.*培养任务/s,
  );
});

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

async function seedDraftFields(page, record, fields) {
  const { csrf_token } = await (
    await page.request.get(`${origin}/api/v1/me`)
  ).json();
  const response = await page.request.patch(
    `${origin}/api/v1/submissions/${record.id}/draft`,
    {
      headers: { "X-CSRF-Token": csrf_token },
      data: {
        ...record.draft,
        ...fields,
        expected_lock_version: record.lock_version,
      },
    },
  );
  assert.equal(response.status(), 200, await response.text());
}

async function archivePaper(t, student, id) {
  const teacher = await login(t, "teacher", "/console.html");
  const { csrf_token } = await (
    await teacher.request.get(origin + "/api/v1/me")
  ).json();
  const current = await record(student, id);
  const decision = await teacher.request.post(
    origin + "/api/v1/submissions/" + id + "/decision",
    {
      headers: {
        "X-CSRF-Token": csrf_token,
        "Idempotency-Key": "archive-paper-" + id,
      },
      data: {
        expected_lock_version: current.lock_version,
        version_id: current.versions[0].id,
        outcome: "approved",
        opinion: "合成论文核验通过",
      },
    },
  );
  assert.equal(decision.status(), 200, await decision.text());
  await expect
    .poll(async () => (await record(student, id)).status)
    .toBe("archived");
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

async function upload(page, id, role) {
  const file = await write(
    page,
    `/${id}/files`,
    "POST",
    () => page.locator("#attachments").setInputFiles(attachment),
    201,
  );
  await page.locator("#attached select").selectOption(role);
  return file.id;
}

async function saveCampus(page, id) {
  await write(
    page,
    `/${id}/draft`,
    "PATCH",
    () => page.locator("#edit-form [value=draft]").click(),
    200,
  );
  await page.locator("#dialog").waitFor({ state: "hidden" });
}

async function openFromRoot(page, title) {
  await page.goto(origin + "/console.html");
  await page
    .locator("#records button")
    .filter({ hasText: title })
    .click({ timeout: 10_000 });
}

test("工作台可直接登记专利、移除误传附件并保存未完成的草稿", async (t) => {
  const page = await login(t, "student1", "/console.html");
  const { id } = await write(
    page,
    "/submissions",
    "POST",
    () => page.locator("#createPatent").click(),
    201,
  );
  const form = page.locator("#draftForm");
  await fill(form, { title: "申请阶段草稿", patent_status: "applied" });
  await write(
    page,
    `/${id}/files`,
    "POST",
    () => form.locator("input[type=file]").setInputFiles(attachment),
    201,
  );
  await form.getByRole("button", { name: "移除关联" }).click();
  await write(
    page,
    `/${id}/draft`,
    "PATCH",
    () => form.getByRole("button", { name: "保存草稿" }).click(),
    200,
  );
  const { draft } = await record(page, id);
  assert.deepEqual(draft.form, {
    title: "申请阶段草稿",
    patent_status: "applied",
  });
  assert.deepEqual(draft.file_ids, []);
  assert.deepEqual(draft.file_roles, {});
});

test("校园端登记专利后从工作台续填，教师可核对公开信息和附件", async (t) => {
  const page = await login(t, "student1");
  const id = await createAchievement(page, "patents", "new-patent");
  const form = page.locator("#edit-form");
  await page.setViewportSize({ width: 390, height: 844 });
  const patent = {
    title: "跨入口专利登记",
    patent_type: "发明",
    patent_status: "published",
    application_number: "CN202610000002.0",
    applicant: "合成大学",
    inventors: "合成合作者、演示学生一",
    application_date: "2026-01-02",
  };
  await fill(form, patent);
  await expect(form.getByLabel("公开号（必填）")).toHaveJSProperty(
    "required",
    true,
  );
  await expect(form.getByLabel("公开日期（必填）")).toHaveAttribute(
    "min",
    "2026-01-02",
  );
  await fill(form, { patent_status: "granted" });
  await expect(form.getByLabel("公开号（选填）")).toHaveJSProperty(
    "required",
    false,
  );
  await expect(form.getByLabel("授权公告号（必填）")).toHaveJSProperty(
    "required",
    true,
  );
  await expect(form.getByLabel("授权日期（必填）")).toHaveAttribute(
    "min",
    "2026-01-02",
  );
  await fill(form, { publication_date: "2026-04-06" });
  await expect(form.getByLabel("公开号（必填）")).toHaveJSProperty(
    "required",
    true,
  );
  await expect(form.locator("[name=grant_date]")).toHaveAttribute(
    "min",
    "2026-04-06",
  );
  await fill(form, { patent_status: "preliminary" });
  await expect(form.locator("[name=publication_date]")).toHaveValue(
    "2026-04-06",
  );
  await expect(form.getByLabel("授权日期（选填）")).toHaveJSProperty(
    "required",
    false,
  );
  await fill(form, { publication_date: "", patent_status: "published" });
  await expect(form.locator("[name=inventor_order]")).toHaveAttribute(
    "max",
    "2",
  );
  assert.ok(
    await form.evaluate((node) => node.scrollWidth <= node.clientWidth + 1),
  );
  const file = await upload(page, id, "patent_publication");
  await saveCampus(page, id);
  assert.deepEqual((await record(page, id)).draft.form, patent);
  await openFromRoot(page, patent.title);
  const root = page.locator("#draftForm");
  await expect(root.locator("[name=patent_status]")).toHaveValue("published");
  await expect(root.getByLabel("公开日期（必填）")).toHaveJSProperty(
    "required",
    true,
  );
  await expect(root.locator("select[aria-label]")).toHaveValue(
    "patent_publication",
  );
  const publication = {
    publication_number: "CN123456789A",
    publication_date: "2026-04-06",
  };
  await fill(root, { inventor_order: "2", ...publication });
  await write(
    page,
    `/${id}/submit`,
    "POST",
    () => root.getByRole("button", { name: "确认并正式提交" }).click(),
    202,
  );
  const snapshot = (await record(page, id)).versions[0].snapshot;
  assert.deepEqual(snapshot.form, {
    ...patent,
    ...publication,
    inventor_order: 2,
  });
  assert.deepEqual(snapshot.file_roles, { [file]: "patent_publication" });
  const teacher = await login(t, "teacher", "/console.html");
  await openFromRoot(teacher, patent.title);
  const version = teacher
    .locator("#detail .version")
    .filter({ hasText: patent.application_number })
    .first();
  await expect(version).toContainText("公开日期");
  await expect(version).toContainText("已公开");
  await expect(version).toContainText("专利公开文件");
  await expect(version).not.toContainText(/patent_status|已发表|论文标题/);
  await teacher.getByRole("button", { name: "打开 Agent 助手" }).click();
  const panel = teacher.getByRole("dialog", { name: "InnoGrad Agent 对话" });
  await panel.getByLabel("你的问题").fill("查看待审核专利");
  const { result } = await write(
    teacher,
    "/turns",
    "POST",
    () => panel.getByRole("button", { name: /发送问题|发送追问/ }).click(),
    200,
  );
  assert.equal(result.applied_query.domain, "patent");
  assert.equal(result.applied_query.time_range.field, "application_date");
  for (const key of ["patent_record_count", "patent_student_count"])
    assert.equal(
      result.summary.metrics.find((metric) => metric.key === key)?.value,
      1,
    );
  const table = panel.locator('[data-component="DataTable"]');
  for (const label of [
    "专利名称",
    "申请号",
    "申请日期",
    "专利状态",
    "公开日期",
    "已公开",
    patent.application_number,
  ])
    await expect(table).toContainText(label);
  await expect(table).not.toContainText(
    /patent_status|已发表|论文标题|list_patents/,
  );
});

for (const spec of [
  {
    section: "software",
    action: "new-software",
    kind: "software_copyright",
    name: "software_name",
    edit: "development_work",
    role: "copyright_certificate",
    fields: {
      software_name: "跨入口回归软著",
      version: "V1.0",
      registration_status: "registered",
      registration_number: "2026SR1234567",
      registration_date: "2026-04-06",
      copyright_holders: "演示学生一\n合成著作权人",
      period: "2026",
      development_work: "实现并验证核心模块",
    },
  },
  {
    section: "projects",
    action: "new-project",
    kind: "research_project",
    name: "project_name",
    edit: "stage_deliverables",
    role: "experiment_report",
    fields: {
      project_name: "跨入口回归科研项目",
      student_role: "other",
      role_description: "维护实验数据",
      completion_date: "2026-04-06",
      period: "2026",
      stage_deliverables: "完成实验与数据校核",
    },
  },
]) {
  test(
    `${spec.kind} 经根控制台进入校园编辑器并保留字段、附件及提交版本`,
    { timeout: 45_000 },
    async (t) => {
      const page = await login(t, "student1");
      const id = await createAchievement(page, spec.section, spec.action);
      const form = page.locator("#edit-form");
      await fill(form, spec.fields);
      if (spec.kind === "software_copyright") {
        const status = form.locator("#sw-reg-status");
        await status.selectOption("applying");
        await status.selectOption("registered");
        for (const field of ["registration_number", "registration_date"])
          await expect(form.locator(`[name=${field}]`)).toHaveValue(
            spec.fields[field],
          );
        const writes = [];
        page.on("request", (request) => {
          if (request.method() === "PATCH") writes.push(request.url());
        });
        await form.locator("[value=submit]").click();
        await expect(page.locator("#toast")).toContainText(
          "登记证书或证明附件",
        );
        assert.deepEqual(writes, []);
      }
      const fileId = await upload(page, id, spec.role);
      const linked = form.locator(".artifact-row [data-art=file_id]");
      if (spec.kind === "research_project") {
        await form.locator("#add-artifact-btn").click();
        await form.locator("[data-art=name]").fill("合成实验报告");
        await form
          .locator("[data-art=url]")
          .fill("https://example.invalid/report");
        await form.locator("[data-art=description]").fill("实验原始记录");
        await linked.selectOption(fileId);
      }
      await saveCampus(page, id);
      let referenced;
      if (spec.kind === "research_project") {
        await page.goto(origin + "/console.html");
        const paper = await write(
          page,
          "/submissions",
          "POST",
          () => page.locator("#createPaper").click(),
          201,
        );
        const root = page.locator("#draftForm");
        await fill(root, {
          title: "科研项目引用的合成论文",
          publication_status: "submitted",
          submission_date: "2026-04-06",
          contribution: "实现合成实验",
        });
        await write(
          page,
          `/${paper.id}/files`,
          "POST",
          () => root.locator("input[type=file]").setInputFiles(attachment),
          201,
        );
        await root.locator("a").waitFor();
        const submitted = await write(
          page,
          `/${paper.id}/submit`,
          "POST",
          () => root.getByRole("button", { name: "确认并正式提交" }).click(),
          202,
        );
        await archivePaper(t, page, paper.id);
        referenced = submitted.version_id;
        await seedDraftFields(page, await record(page, id), {
          reference_ids: [paper.id],
        });
      }
      const original = (await record(page, id)).draft;
      const openEditor = async () => {
        await openFromRoot(page, spec.fields[spec.name]);
        await page.waitForURL(`**/prototype/**#${spec.section}`, {
          timeout: 5_000,
        });
        await page.locator(`#dialog [data-action="edit:${id}"]`).click();
        await form.waitFor();
        assert.equal(
          await form.locator("#attached select").inputValue(),
          spec.role,
        );
        if (spec.kind === "research_project")
          assert.equal(await linked.inputValue(), fileId);
      };
      const edited = `${spec.fields[spec.edit]}，已补充复核结果`;
      await openEditor();
      for (const [field, value] of Object.entries(spec.fields))
        assert.equal(await form.locator(`[name=${field}]`).inputValue(), value);
      await fill(form, { [spec.edit]: edited });
      await saveCampus(page, id);
      const expected = {
        ...original,
        form: { ...original.form, [spec.edit]: edited },
      };
      assert.deepEqual((await record(page, id)).draft, expected);

      await openEditor();
      assert.equal(
        await form.locator(`[name=${spec.edit}]`).inputValue(),
        edited,
      );
      if (evidence)
        await page.screenshot({
          path: path.join(evidence, `${spec.section}-reopened.png`),
        });
      await write(
        page,
        `/${id}/submit`,
        "POST",
        () => form.locator("[value=submit]").click(),
        202,
      );
      const receipt = page.locator("#dialog");
      await form.waitFor({ state: "hidden" });
      await receipt.getByText(/已正式提交（第 1 次提交）/).waitFor();
      await receipt.getByLabel("关闭", { exact: true }).click();
      await receipt.waitFor({ state: "hidden" });
      const submitted = await record(page, id);
      assert.equal(submitted.status, "pending_review");
      assert.equal(submitted.versions.length, 1);
      const snapshot = submitted.versions[0].snapshot;
      for (const [key, value] of Object.entries(expected.form))
        assert.deepEqual(snapshot.form[key], value, key);
      assert.deepEqual(snapshot.file_ids, [fileId]);
      assert.deepEqual(snapshot.file_roles, { [fileId]: spec.role });
      assert.deepEqual(
        snapshot.references.map((ref) => ref.version_id),
        referenced ? [referenced] : [],
      );
      const download = await page.request.get(
        `${origin}/api/v1/files/${fileId}/download`,
      );
      assert.equal(download.status(), 200);
      assert.deepEqual(await download.body(), await readFile(attachment));

      const teacher = await login(t, "teacher", "/console.html");
      const panel = teacher.getByRole("dialog", {
        name: "InnoGrad Agent 对话",
      });
      const openChat = () =>
        teacher.getByRole("button", { name: "打开 Agent 助手" }).click();
      await openChat();
      const query =
        spec.kind === "research_project"
          ? "查看待审核科研项目"
          : "查看待审核软著";
      await panel.getByLabel("你的问题").fill(query);
      const response = await write(
        teacher,
        "/turns",
        "POST",
        () => panel.getByRole("button", { name: /发送问题|发送追问/ }).click(),
        200,
      );
      assert.equal(response.result.applied_query.domain, spec.kind);
      assert.equal(response.result.sources[0].files[0].file_id, fileId);
      const table = panel.locator('[data-component="DataTable"]');
      const source = panel
        .getByLabel("材料来源", { exact: true })
        .getByRole("button")
        .filter({ hasText: spec.fields[spec.name] });
      const verifyResults = async () => {
        await table
          .getByText(spec.fields[spec.name], { exact: true })
          .waitFor({ timeout: 5000 });
        await source.click({ timeout: 5000 });
        const drawer = panel.getByRole("dialog", { name: "原始材料" });
        await drawer
          .locator(`a[href="/api/v1/files/${fileId}/download"]`)
          .waitFor({ timeout: 5000 });
        await drawer.getByRole("button", { name: "打开材料页面" }).click();
        await teacher
          .locator(`#detail a[href="/api/v1/files/${fileId}/download"]`)
          .waitFor({ timeout: 5000 });
      };
      await verifyResults();
      await teacher.reload();
      await openChat();
      await verifyResults();
      await teacher.keyboard.press("Escape");
      await openFromRoot(teacher, spec.fields[spec.name]);
      await teacher
        .locator("#detail")
        .getByRole("button", { name: "退回补正" })
        .waitFor();
      assert.equal(new URL(teacher.url()).pathname, "/console.html");
      await teacher
        .locator(
          '#detail textarea[placeholder="填写审核依据或可执行的补正意见"]',
        )
        .fill("请复核测试材料");
      await write(
        teacher,
        `/${id}/decision`,
        "POST",
        () => teacher.getByRole("button", { name: "退回补正" }).click(),
        200,
      );
      await openEditor();
      assert.equal(
        await form.locator(`[name=${spec.edit}]`).inputValue(),
        edited,
      );
    },
  );
}

test(
  "根控制台保存校园论文和年度报告时保留未显示的字段",
  { timeout: 60_000 },
  async (t) => {
    const page = await login(t, "student1");
    const id = await createAchievement(page, "papers", "new-paper");
    const paper = {
      title: "跨入口完整论文",
      publication_status: "published",
      publication_date: "2026-04-06",
      journal: "合成期刊",
      authors: "演示学生一\n合成合作者",
      author_order: "1",
      author_identity: "first_author",
      doi: "10.1234/innograd.cross-entry",
      article_url: "https://example.invalid/paper",
      contribution: "实现并验证原型",
    };
    await fill(page.locator("#edit-form"), paper);
    const paperFile = await upload(page, id, "paper_fulltext");
    await saveCampus(page, id);
    const original = (await record(page, id)).draft;
    await openFromRoot(page, paper.title);
    const root = page.locator("#draftForm");
    await fill(root, { contribution: "" });
    await write(
      page,
      `/${id}/draft`,
      "PATCH",
      () => root.getByRole("button", { name: "保存草稿" }).click(),
      200,
    );
    assert.deepEqual((await record(page, id)).draft, {
      ...original,
      form: { ...original.form, contribution: "" },
    });
    await fill(root, { contribution: "从根控制台补充论文贡献" });
    await write(
      page,
      `/${id}/submit`,
      "POST",
      () => root.getByRole("button", { name: "确认并正式提交" }).click(),
      202,
    );
    await archivePaper(t, page, id);
    const paperSnapshot = (await record(page, id)).versions[0].snapshot;
    assert.equal(paperSnapshot.form.authors[0].is_self, true);
    assert.equal(paperSnapshot.form.doi, paper.doi);
    assert.deepEqual(paperSnapshot.file_roles, {
      [paperFile]: "paper_fulltext",
    });

    const student = await (
      await page.request.get(`${origin}/api/v1/me`)
    ).json();
    const manager = await login(t, "manager", "/console.html");
    const task = await write(
      manager,
      "/cultivation-tasks",
      "POST",
      async () => {
        const form = manager.locator("#taskForm");
        await fill(form, {
          title: "跨入口年度任务",
          period: "2026",
          deadline: "2099-12-30T23:59",
        });
        await form.locator(`[name=student_ids][value="${student.id}"]`).check();
        await form.locator("button").click();
      },
      201,
    );
    await page.goto(origin + "/prototype/#tasks");
    await page.locator(`[data-action="task:${task.id}"]`).first().click();
    const annual = await write(
      page,
      "/submissions",
      "POST",
      () => page.locator(`[data-action="start-task:${task.id}"]`).click(),
      201,
    );
    const annualForm = page.locator("#edit-form");
    const title = "跨入口年度培养报告";
    await fill(annualForm, {
      title,
      summary: "合成年度进展",
      plan: "复核下一阶段实验",
    });
    await annualForm.locator(`[name=reference_ids][value="${id}"]`).check();
    const annualFile = await upload(page, annual.id, "other_proof");
    await saveCampus(page, annual.id);
    const annualDraft = (await record(page, annual.id)).draft;
    await openFromRoot(page, title);
    await fill(root, { summary: "从根控制台更新年度总结" });
    await write(
      page,
      `/${annual.id}/draft`,
      "PATCH",
      () => root.getByRole("button", { name: "保存草稿" }).click(),
      200,
    );
    assert.deepEqual((await record(page, annual.id)).draft, {
      ...annualDraft,
      form: { ...annualDraft.form, summary: "从根控制台更新年度总结" },
    });
    await write(
      page,
      `/${annual.id}/submit`,
      "POST",
      () => root.getByRole("button", { name: "确认并正式提交" }).click(),
      202,
    );
    const annualSnapshot = (await record(page, annual.id)).versions[0].snapshot;
    assert.equal(annualSnapshot.form.plan, annualDraft.form.plan);
    assert.deepEqual(annualSnapshot.file_ids, [annualFile]);
    assert.equal(
      annualSnapshot.references.find((ref) => ref.submission_id === id)
        ?.version_id,
      (await record(page, id)).current_version_id,
    );
  },
);

test(
  "根控制台保留竞赛成员标记及交流材料的条件字段",
  { timeout: 45_000 },
  async (t) => {
    const page = await login(t, "student1");
    const form = page.locator("#edit-form");
    const root = page.locator("#draftForm");
    const saveRoot = (id) =>
      write(
        page,
        `/${id}/draft`,
        "PATCH",
        () => root.getByRole("button", { name: "保存草稿" }).click(),
        200,
      );
    const submitRoot = (id) =>
      write(
        page,
        `/${id}/submit`,
        "POST",
        () => root.getByRole("button", { name: "确认并正式提交" }).click(),
        202,
      );

    const competition = await createAchievement(
      page,
      "competitions",
      "new-competition",
    );
    const competitionName = "跨入口回归竞赛";
    await fill(form, {
      competition_name: competitionName,
      organizer: "合成主办方",
      award_level: "校级一等奖",
      award_date: "2026-04-06",
      my_role: "队长",
      team_members: "演示学生一\n演示学生一\n合成队员",
      publicity_url: "https://example.invalid/award",
    });
    await saveCampus(page, competition);
    const draft = await record(page, competition);
    const originalForm = draft.draft.form;
    const originalMembers = originalForm.team_members.map((member, index) =>
      index === 0 ? { ...member, is_self: true } : member,
    );
    await seedDraftFields(page, draft, {
      form: { ...originalForm, team_members: originalMembers },
    });

    await openFromRoot(page, competitionName);
    await fill(root, { description: "补充竞赛说明" });
    await saveRoot(competition);
    assert.deepEqual(
      (await record(page, competition)).draft.form.team_members,
      originalMembers,
    );
    await fill(root, { team_members: "合成队员、演示学生一、演示学生一" });
    await saveRoot(competition);
    await page.goto(origin + "/prototype/#competitions");
    await page.locator(`[data-action="record:${competition}"]`).click();
    await page.locator(`[data-action="edit:${competition}"]`).click();
    await fill(form, {
      team_members: "合成队员\n演示学生一\n演示学生一\n另一合成队员",
    });
    await saveCampus(page, competition);
    const expectedMembers = [
      { name: "合成队员", order: 1 },
      { name: "演示学生一", order: 2, is_self: true },
      { name: "演示学生一", order: 3 },
      { name: "另一合成队员", order: 4 },
    ];
    assert.deepEqual(
      (await record(page, competition)).draft.form.team_members,
      expectedMembers,
    );
    await openFromRoot(page, competitionName);
    await submitRoot(competition);
    const competitionForm = (await record(page, competition)).versions[0]
      .snapshot.form;
    assert.deepEqual(competitionForm.team_members, expectedMembers);
    assert.equal(competitionForm.competition_metadata_version, 1);
    assert.equal(competitionForm.team_size, 4);
    assert.equal(competitionForm.proof_mode, "link_only");

    await page.goto(origin + "/prototype/");
    const exchange = await createAchievement(page, "exchanges", "new-exchange");
    const activity = "跨入口回归学术交流";
    await form.locator("[name=participation_mode][value=talk]").check();
    await fill(form, {
      activity_name: activity,
      activity_date: "2026-04-06",
      end_date: "2026-04-07",
      presentation_title: "合成报告",
    });
    const fileId = await upload(page, exchange, "presentation_proof");
    await saveCampus(page, exchange);
    const original = (await record(page, exchange)).draft;
    await openFromRoot(page, activity);
    await fill(root, { participation_summary: "补充交流说明" });
    await saveRoot(exchange);
    assert.deepEqual((await record(page, exchange)).draft, {
      ...original,
      form: { ...original.form, participation_summary: "补充交流说明" },
    });
    await submitRoot(exchange);
    const snapshot = (await record(page, exchange)).versions[0].snapshot;
    assert.equal(snapshot.form.presentation_title, "合成报告");
    assert.deepEqual(snapshot.file_roles, { [fileId]: "presentation_proof" });
  },
);

async function retryLostReply(page, endpoint) {
  const submit = page.locator("#modal-form button.primary");
  const requests = [];
  await page.route("**/api/v1" + endpoint, async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    const response = await route.fetch();
    requests.push({
      key: await route.request().headerValue("idempotency-key"),
      id: (await response.json()).id,
    });
    if (requests.length === 1) return route.abort("failed");
    await route.fulfill({ response });
  });
  await submit.click();
  await expect(page.locator("#toast")).toContainText("网络连接中断");
  const result = await write(page, endpoint, "POST", () => submit.click(), 201);
  assert.ok(requests[0].key);
  assert.ok(result.id);
  assert.deepEqual(requests, [requests[0], requests[0]]);
  return result.id;
}

test("单一教师需确认创建，丢失响应后重试只创建一份成果", async (t) => {
  const page = await login(t, "student2");
  await openSidebarPage(page, "competitions");
  await page.locator("[data-action=new-competition]").click();
  await expect(page.locator("#modal-form")).toContainText("上海智能教育研究院");
  await expect(page.locator("#modal-form select")).toHaveCount(0);
  const first = await retryLostReply(page, "/submissions");
  await page.locator("#edit-form").waitFor();
  await page.locator(".dialog-head [data-close]").click();
  const second = await createAchievement(
    page,
    "competitions",
    "new-competition",
  );
  assert.notEqual(first, second);
});

test("发布任务丢失响应后重试，学生立即重开同一份工作稿", async (t) => {
  const manager = await login(t, "manager");
  await openSidebarPage(manager, "scholarship");
  await manager.locator('[data-action="new-task:scholarship"]').click();
  const form = manager.locator("#modal-form");
  await fill(form, {
    title: "重试与重开",
    deadline: "2099-12-31",
    rule_id: "scholarship-1",
    period: "2026",
    reference_start: "2026-01-01",
    reference_end: "2026-12-31",
  });
  await form.getByLabel(/演示学生二/).check();
  const endpoint = "**/api/v1/cultivation-tasks";
  await manager.route(
    endpoint,
    (route) => route.fulfill({ status: 201, body: "{" }),
    { times: 1 },
  );
  const [initial] = await Promise.all([
    manager.waitForRequest(endpoint),
    form.locator("button.primary").click(),
  ]);
  await expect(manager.locator("#toast")).toContainText("未收到完整的创建结果");
  await form.locator("[name=title]").fill("修改名称后重试");
  const next = manager.waitForRequest(endpoint);
  const task = await retryLostReply(manager, "/cultivation-tasks");
  assert.notEqual(
    await initial.headerValue("idempotency-key"),
    await (await next).headerValue("idempotency-key"),
  );
  const page = await login(t, "student2");
  await openSidebarPage(page, "scholarship");
  const start = page.locator(`[data-action="start-task:${task}"]`);
  const posts = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/submissions") && r.method() === "POST")
      posts.push(r.url());
  });
  await start.click();
  await page.locator("#assessment-edit").waitFor();
  await page.locator(".dialog-head [data-close]").click();
  await start.click();
  await expect(page.locator("#assessment-edit")).toBeVisible();
  assert.equal(posts.length, 1);
});

test("项目附件替换后手填成果与提交版本关联新附件", async (t) => {
  const page = await login(t, "student2");
  const id = await createAchievement(page, "projects", "new-project");
  const form = page.locator("#edit-form");
  const first = await upload(page, id, "experiment_report");
  await fill(form, {
    project_name: "替换附件测试",
    completion_date: "2026-03-02",
    stage_deliverables: "完成实验",
  });
  await form.locator("#add-artifact-btn").click();
  await form.locator("[data-art=name]").fill("手填实验报告");
  const linked = form.locator("[data-art=file_id]");
  await linked.selectOption(first);
  const [chooser] = await Promise.all([
    page.waitForEvent("filechooser"),
    form.locator("[data-replace-file]").click(),
  ]);
  const replacement = await write(
    page,
    `/${id}/files`,
    "POST",
    () => chooser.setFiles(attachment),
    201,
  );
  assert.notEqual(replacement.id, first);
  await expect(linked).toHaveValue(replacement.id);
  await write(
    page,
    `/${id}/submit`,
    "POST",
    () => form.locator("[value=submit]").click(),
    202,
  );
  const { snapshot } = (await record(page, id)).versions[0];
  assert.deepEqual(snapshot.file_ids, [replacement.id]);
  assert.equal(snapshot.form.linked_artifacts[0].file_id, replacement.id);
  assert.equal(snapshot.form.linked_artifacts[0].name, "手填实验报告");
});

test("批量附件逐项报告无效文件并保存后续成功项", async (t) => {
  const page = await login(t, "student2");
  const id = await createAchievement(page, "exchanges", "new-exchange");
  const pdf = await readFile(attachment);
  const files = ["A", "B", "C", "D"].map((name) => ({
    name: name + ".pdf",
    mimeType: "application/pdf",
    buffer: ["B", "D"].includes(name) ? Buffer.from("invalid") : pdf,
  }));
  await page.locator("#attachments").setInputFiles(files);
  await expect(page.locator("#attached")).toContainText("C.pdf");
  for (const name of ["B.pdf", "D.pdf"])
    await expect(page.locator("#upload-dropzone [role=alert]")).toContainText(
      name,
    );
  await saveCampus(page, id);
  assert.equal((await record(page, id)).draft.file_ids.length, 2);
});

test("导入成功后名单刷新失败仍显示初始凭据", async (t) => {
  const page = await login(t, "manager");
  await openSidebarPage(page, "students");
  await page.locator("[data-action=import]").click();
  await page.locator("#csv-file").setInputFiles({
    name: "students.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(
      "姓名,学号,年级,专业,导师,研究方向\n导入测试,202609901,2026,教育学,上海智能教育研究院,智能教育",
    ),
  });
  await page.route("**/api/v1/students", (route) => route.abort("failed"));
  const result = await write(
    page,
    "/commit",
    "POST",
    () => page.locator("#confirm-import").click(),
    200,
  );
  await expect(page.locator("#toast")).toContainText("网络连接中断");
  await expect(page.locator("#dialog code")).toHaveText(
    result.created[0].initial_password,
  );
});
