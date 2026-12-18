const { openSidebarPage } = require("./open-sidebar-page.cjs");
const { before, after, test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
let server, browser, origin;
before(async () => {
  const { createServer } = await import("vite");
  server = await createServer({
    root: path.resolve(__dirname, "../.."),
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
    logLevel: "error",
  });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch(
    process.env.PLAYWRIGHT_CHANNEL
      ? { channel: process.env.PLAYWRIGHT_CHANNEL }
      : {},
  );
});
after(async () => {
  await browser?.close();
  await server?.close();
});

test("merged achievements keep campus layout and save all four forms through the UI", async () => {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
  });
  const page = await context.newPage();
  const errors = [],
    records = [],
    writes = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const student = {
    id: "s1",
    role: "student",
    name: "合并测试学生",
    number: "001",
    year: "2026",
    teachers: [],
  };
  await context.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const endpoint = new URL(request.url()).pathname.slice("/api/v1".length);
    const respond = (json, status = 200) => route.fulfill({ json, status });
    if (endpoint === "/me")
      return respond({ ...student, csrf_token: "test-csrf" });
    if (endpoint === "/people")
      return respond([
        student,
        { id: "t1", role: "teacher", name: "测试导师" },
      ]);
    if (endpoint === "/students") return respond([student]);
    if (endpoint === "/review-notifications" && request.method() === "GET")
      return respond([]);
    if (endpoint === "/ai/capabilities" || endpoint === "/workspace/status")
      return respond({});
    if (endpoint === "/submissions" && request.method() === "POST") {
      const { kind, reviewer_id } = request.postDataJSON();
      const record = {
        id: `r${records.length}`,
        student_id: "s1",
        reviewer_id,
        kind,
        status: "draft",
        lock_version: 0,
        created_at: "2026-12-02T00:00:00Z",
        versions: [],
        files: [],
        decisions: [],
        reviewer_changes: [],
        corrections: [],
        ai_jobs: [],
        draft: { form: {}, file_ids: [], file_roles: {}, reference_ids: [] },
      };
      records.push(record);
      return respond(record, 201);
    }
    if (endpoint === "/submissions") return respond(records);
    if (endpoint.startsWith("/submissions/")) {
      const record = records.find((r) => r.id === endpoint.split("/")[2]);
      if (endpoint.endsWith("/draft")) {
        const payload = request.postDataJSON();
        assert.equal(payload.expected_lock_version, record.lock_version);
        record.draft = payload;
        record.lock_version++;
        writes.push({ kind: record.kind, ...payload });
      }
      return respond(record);
    }
    return respond([]);
  });
  try {
    await page.goto(origin + "/prototype/");
    await page.locator(".campus-masthead").waitFor();
    assert.equal(await page.locator(".hero").count(), 1);
    assert.equal(await page.locator(".dashboard-grid").count(), 1);
    assert.equal(
      await page
        .locator('link[href*="enterprise"], link[href*="fonts.css"]')
        .count(),
      0,
    );
    if (process.env.VISUAL_ACCEPTANCE_DIR) {
      await page.screenshot({
        path: path.join(
          process.env.VISUAL_ACCEPTANCE_DIR,
          "achievement-merge-layout.png",
        ),
      });
    }
    const cases = [
      {
        page: "software",
        action: "new-software",
        kind: "software_copyright",
        fields: {
          software_name: "测试软件",
          version: "1.0",
          copyright_holders: "测试学生",
          development_work: "实现核心模块",
        },
      },
      {
        page: "projects",
        action: "new-project",
        kind: "research_project",
        fields: {
          project_name: "测试科研项目",
          stage_deliverables: "完成实验与报告",
          completion_date: "2026-12-02",
        },
      },
      {
        page: "competitions",
        action: "new-competition",
        kind: "competition",
        fields: {
          competition_name: "测试竞赛",
          organizer: "测试组织",
          award_level: "一等奖",
          award_date: "2026-12-02",
          my_role: "队长",
          team_members: "张三\n李四",
          publicity_url: "https://example.org/award",
        },
      },
      {
        page: "exchanges",
        action: "new-exchange",
        kind: "exchange",
        fields: {
          activity_name: "测试交流",
          activity_date: "2026-12-02",
          practice_task_description: "完成实践评测",
        },
      },
    ];
    for (const spec of cases) {
      await openSidebarPage(page, spec.page);
      await page.locator(`[data-action="${spec.action}"]`).click();
      await page.locator("#modal-form button.primary").click();
      await page.locator("#edit-form").waitFor();
      if (spec.kind === "exchange")
        await page
          .locator('input[name="participation_mode"][value="practice_task"]')
          .check();
      for (const [name, value] of Object.entries(spec.fields))
        await page.locator(`#edit-form [name="${name}"]`).fill(value);
      if (spec.kind === "software_copyright") {
        await page
          .locator('[name="registration_status"]')
          .selectOption("registered");
        assert.equal(
          await page.locator('[name="registration_number"]').isVisible(),
          true,
        );
        await page
          .locator('[name="registration_status"]')
          .selectOption("unregistered");
      }
      await page.locator('#edit-form button[value="draft"]').click();
      await page.waitForFunction(() => !document.querySelector("#dialog").open);
      const saved = writes.at(-1);
      assert.equal(saved.kind, spec.kind);
      for (const [name, value] of Object.entries(spec.fields)) {
        if (name === "copyright_holders")
          assert.deepEqual(saved.form[name], [value]);
        else if (name === "team_members")
          assert.deepEqual(saved.form[name], [
            { name: "张三", order: 1 },
            { name: "李四", order: 2 },
          ]);
        else assert.equal(saved.form[name], value);
      }
      await page.locator(`[data-action="record:${records.at(-1).id}"]`).click();
      await page.locator("#dialog[open]").waitFor();
      await page.locator("#dialog [data-close]").first().click();
    }
    assert.equal(writes.length, 4);
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
});
