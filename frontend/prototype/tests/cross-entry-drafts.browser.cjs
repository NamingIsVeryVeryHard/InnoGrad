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
  const form = page.locator(entry === "/" ? "#loginForm" : "#auth-form");
  await form.locator("[name=username]").fill(username);
  await form.locator("input[type=password]").fill(credentials[username]);
  await form.locator("button").click();
  await page
    .locator(
      entry === "/" ? '#identity button:has-text("退出")' : ".campus-masthead",
    )
    .waitFor();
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
  await page.goto(origin + "/");
  await page
    .locator("#records button")
    .filter({ hasText: title })
    .click({ timeout: 10_000 });
}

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
        await page.goto(origin + "/");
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
      await receipt.getByText(/已正式提交 V1/).waitFor();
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

      const teacher = await login(t, "teacher", "/");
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
      assert.equal(new URL(teacher.url()).pathname, "/");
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
    const paperSnapshot = (await record(page, id)).versions[0].snapshot;
    assert.equal(paperSnapshot.form.authors[0].is_self, true);
    assert.equal(paperSnapshot.form.doi, paper.doi);
    assert.deepEqual(paperSnapshot.file_roles, {
      [paperFile]: "paper_fulltext",
    });

    const student = await (
      await page.request.get(`${origin}/api/v1/me`)
    ).json();
    const manager = await login(t, "manager", "/");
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
      annualSnapshot.references[0].version_id,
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
