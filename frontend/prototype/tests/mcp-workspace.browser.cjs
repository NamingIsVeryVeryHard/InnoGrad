const { after, before, test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

let server;
let browser;
let origin;

before(async () => {
  const { createServer } = await import("vite");
  server = await createServer({
    root: path.resolve(__dirname, "../.."),
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
    optimizeDeps: {
      entries: ["index.html", "prototype/index.html", "console.html"],
    },
    logLevel: "error",
  });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch();
});

after(async () => {
  await browser?.close();
  await server?.close();
});

const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const sample = (name) => ({
  name,
  mimeType: "application/pdf",
  buffer: Buffer.from("synthetic material"),
});

async function campus(t, initialRole, handle, upload) {
  const page = await browser.newPage();
  page.setDefaultTimeout(8000);
  const errors = [];
  const calls = [];
  let role = initialRole;
  t.after(async () => {
    if (t.passed === false && !page.isClosed()) {
      t.diagnostic(
        await page
          .locator(".mcp-workspace")
          .allInnerTexts()
          .then((texts) => texts.join("\n")),
      );
      t.diagnostic(calls.map(({ name }) => name).join(" → "));
    }
    await page.close();
    assert.deepEqual(errors, []);
  });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const endpoint = new URL(request.url()).pathname.slice("/api/v1".length);
    const user = () => ({ id: "test-" + role, name: "校园用户", role });
    const csrf = () => "session-" + role;
    const respond = (json, status = 200) => route.fulfill({ json, status });
    try {
      if (endpoint === "/me")
        return role
          ? respond({ ...user(), csrf_token: csrf() })
          : respond({ detail: "请登录" }, 401);
      if (endpoint === "/auth/login") {
        role = request.postDataJSON().username;
        return respond({ user: user(), csrf_token: csrf() });
      }
      if (endpoint === "/auth/logout") {
        role = null;
        return respond({});
      }
      if (endpoint === "/workbench/summary")
        return respond({
          students: [],
          student_count: 0,
          tasks: [],
          task_count: 0,
          status_counts: {},
          reminders: [],
          reminder_count: 0,
          archived: 0,
          todos: Object.fromEntries(
            ["all", "pending", "returned"].map((key) => [
              key,
              { count: 0, items: [] },
            ]),
          ),
        });
      if (endpoint === "/workspace/mcp" || endpoint.startsWith("/intake/")) {
        assert.ok(role);
        assert.equal(request.method(), "POST");
        assert.equal(request.headers()["x-csrf-token"], csrf());
        if (endpoint.startsWith("/intake/")) {
          assert.match(
            request.headers()["content-type"],
            /^multipart\/form-data/,
          );
          assert.match(
            request.postDataBuffer().toString(),
            /name="file"; filename="/,
          );
          return upload(request, respond, endpoint);
        }
        const { name, arguments: args } = request.postDataJSON();
        if (
          [
            "list_jobs",
            "get_job",
            "get_submission",
            "get_upload",
            "list_review_operations",
          ].includes(name)
        )
          assert.equal(args.idempotency_key, undefined);
        else assert.ok(args.idempotency_key);
        calls.push({ name, args });
        return handle(name, args, respond, role);
      }
      if (endpoint === "/confirm/review")
        return route.fulfill({
          contentType: "text/html",
          body: "<h1>Confirm on campus</h1>",
        });
      return respond([]);
    } catch (error) {
      errors.push(error.message);
      return respond({ detail: error.message }, 500);
    }
  });
  await page.goto(origin + "/prototype/");
  const panel = page.getByRole("region", { name: "Agent 工作台" });
  if (initialRole) await panel.waitFor();
  async function login(name) {
    await page.locator("[name=username]").fill(name);
    await page.locator("[name=password]").fill("fixture");
    await page.locator("#auth-form button").click();
    await panel.waitFor();
  }
  return { page, panel, calls, login };
}

test("登录后接续其他客户端的任务，按当前版本解决归属并隔离下次登录", async (t) => {
  const job = {
    job_id: "other-client-01",
    status: "needs_input",
    purpose: "student_records",
    version: 4,
    items: [
      {
        key: "row-1",
        summary: "两位同名学生，请核对学号",
        status: "needs_input",
        data: {},
      },
    ],
  };
  const { page, panel, login, calls } = await campus(
    t,
    null,
    (name, args, respond, role) => {
      if (name === "list_jobs")
        return respond({ items: role === "manager" ? [job] : [] });
      if (name === "get_job") {
        assert.equal(args.job_id, job.job_id);
        return respond(job);
      }
      assert.equal(name, "resolve_item");
      assert.equal(args.expected_version, job.version);
      assert.equal(args.key, "row-1");
      assert.deepEqual(args.answer, { student_number: "S02" });
      job.version++;
      if (job.version === 5)
        return respond({ detail: "任务已有更新，请核对后重试" }, 409);
      job.status = job.items[0].status = "done";
      job.items[0].summary = "已归入 S02";
      return respond(job);
    },
  );
  assert.equal(await panel.count(), 0);
  assert.equal(calls.length, 0);
  await login("manager");
  await panel.getByText("1 项待我处理").waitFor();
  await panel.getByRole("button", { name: /other-client-01/ }).press("Enter");
  await panel.getByLabel("学号").fill(" S02 ");
  await panel.getByLabel("学号").press("Enter");
  await panel.getByText("任务已有更新，请核对后重试").waitFor();
  await page.waitForFunction(
    () =>
      document.querySelector(".mcp-workspace__reply button")?.disabled ===
      false,
  );
  await button(panel, "提交补充").click();
  await panel.getByText("已归入 S02").waitFor();
  await button(panel, "返回任务").click();
  await button(panel, "全部任务").click();
  await panel.getByText("other-client-01").waitFor();
  await panel
    .getByLabel("上传文件", { exact: true })
    .setInputFiles(sample("待发送.pdf"));
  await page.locator(".campus-topnav [data-page=tasks]").click();
  await panel.waitFor({ state: "detached" });
  await page.locator(".campus-topnav [data-page=dashboard]").click();
  await panel.getByText("待发送.pdf", { exact: true }).waitFor();
  await page.locator("[data-action=logout]").click();
  await login("student");
  await panel.getByText("暂无未完成任务。").waitFor();
  assert.doesNotMatch(
    await panel.innerText(),
    /S02|待发送.pdf|other-client-01/,
  );
  assert.equal(await page.locator("#innograd-agent").count(), 0);
});

test("多选和文件夹合并投递，失败重试、轮询、论文补充与本人确认", async (t) => {
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), "mcp-materials-"));
  t.after(() => fs.rm(folder, { recursive: true, force: true }));
  await fs.writeFile(
    path.join(folder, "attachment.pdf"),
    "synthetic attachment",
  );
  const job = {
    job_id: "paper-batch",
    status: "queued",
    purpose: "paper",
    version: 1,
    items: [],
  };
  const draft = {
    submission_id: "paper-1",
    lock_version: 3,
    form: { title: "论文样例", authors: ["作者甲"] },
    missing: ["contribution"],
  };
  let started = false;
  let startKey;
  let reads = 0;
  const uploaded = [];
  const { page, panel } = await campus(
    t,
    "student",
    (name, args, respond) => {
      switch (name) {
        case "list_jobs":
          return respond({ items: started ? [job] : [] });
        case "prepare_upload":
          return respond({ upload_id: "batch-1" });
        case "get_upload":
          return respond({
            files: [{ name: "attachment.pdf", file_id: "file-3" }],
          });
        case "start_intake":
          assert.equal(args.upload_id, "batch-1");
          assert.deepEqual(args.file_ids, ["file-1", "file-2", "file-3"]);
          assert.equal(args.purpose, "paper");
          if (!startKey) {
            startKey = args.idempotency_key;
            return respond({ detail: "暂时不可用" }, 503);
          }
          assert.equal(args.idempotency_key, startKey);
          started = true;
          return respond(job);
        case "get_job":
          assert.equal(args.job_id, job.job_id);
          if (++reads === 1) job.status = "running";
          if (reads === 2) {
            job.version++;
            job.status = "needs_input";
            job.items = [
              {
                key: "paper",
                status: "needs_input",
                summary: "请补充本人贡献",
                data: draft,
              },
            ];
          }
          return respond(job);
        case "resolve_item":
          assert.equal(args.expected_version, 2);
          assert.deepEqual(args.answer, {
            contribution: "我负责实验设计和数据分析。",
          });
          draft.form.contribution = args.answer.contribution;
          draft.missing = [];
          draft.lock_version++;
          job.version++;
          job.status = job.items[0].status = "done";
          job.items[0].summary = "草稿材料已齐";
          return respond(job);
        case "get_submission":
          return respond({ ...draft, status: "draft" });
        case "submit_for_review":
          assert.equal(args.submission_id, "paper-1");
          assert.equal(args.expected_version, 4);
          return respond({
            status: "confirmation_required",
            confirmation_id: "review",
            confirmation_url: "/api/v1/confirm/review",
          });
        default:
          assert.fail(name);
      }
    },
    (request, respond, endpoint) => {
      assert.equal(endpoint, "/intake/batch-1/files");
      const file = /filename="(.+?)"/.exec(
        request.postDataBuffer().toString(),
      )[1];
      uploaded.push(file);
      if (uploaded.length === 2)
        return respond({ detail: "单件上传失败" }, 422);
      if (file === "attachment.pdf") return respond({ uploaded: true });
      return respond({ file_id: file === "one.pdf" ? "file-1" : "file-2" });
    },
  );
  await panel
    .getByLabel("上传文件", { exact: true })
    .setInputFiles([sample("one.pdf"), sample("two.pdf")]);
  await panel.getByLabel("上传文件夹").setInputFiles(folder);
  await panel.getByText(path.basename(folder) + "/attachment.pdf").waitFor();
  await panel.getByLabel(/一句话说明/).fill("请整理这篇论文");
  await button(panel, "投递材料").click();
  await panel.getByText("单件上传失败").waitFor();
  await button(panel, "重试上传").click();
  await panel.getByText("暂时不可用").waitFor();
  await button(panel, "投递材料").click();
  await panel.getByRole("progressbar", { name: "后台处理进度" }).waitFor();
  await panel.getByLabel("本人贡献").fill("我负责实验设计和数据分析。");
  assert.deepEqual(uploaded, [
    "one.pdf",
    "two.pdf",
    "attachment.pdf",
    "two.pdf",
  ]);
  assert.equal(await button(panel, "确认提交").count(), 0);
  assert.equal(
    await panel
      .getByRole("link", { name: /编辑论文草稿/ })
      .getAttribute("href"),
    "?record=paper-1&edit=1#tasks",
  );
  await button(panel, "提交补充").click();
  await panel.getByText("我负责实验设计和数据分析。").waitFor();
  await button(panel, "确认提交").click();
  await page.waitForURL(origin + "/api/v1/confirm/review");
});

test("超过单批上限时保留剩余文件，先处理上传成功的文件并续投失败件", async (t) => {
  const jobs = [];
  let tickets = 0;
  let uploads = 0;
  const { panel } = await campus(
    t,
    "manager",
    (name, args, respond) => {
      if (name === "list_jobs") return respond({ items: jobs });
      if (name === "prepare_upload")
        return respond({ upload_id: "batch-" + ++tickets });
      if (name === "get_job")
        return respond(jobs.find((job) => job.job_id === args.job_id));
      assert.equal(name, "start_intake");
      assert.equal(args.purpose, "preview");
      assert.equal(args.upload_id, "batch-" + tickets);
      const job = {
        job_id: "batch-job-" + tickets,
        status: "done",
        items: [],
        version: 1,
        count: args.file_ids.length,
      };
      jobs.unshift(job);
      return respond(job);
    },
    (request, respond) => {
      if (++uploads === 1) return respond({ detail: "附件缺少内容" }, 422);
      return respond({ file_id: "file-" + uploads });
    },
  );
  const files = Array.from({ length: 31 }, (_, i) =>
    sample("material-" + i + ".pdf"),
  );
  await panel.getByLabel("上传文件", { exact: true }).setInputFiles(files);
  await panel.getByLabel(/一句话说明/).fill("帮我看看这些材料");
  await button(panel, "投递前 30 个文件").click();
  await button(panel, "先处理已上传文件").click();
  await panel.getByText(/还剩 2 个/).waitFor();
  assert.equal(uploads, 30);
  assert.equal(jobs[0].count, 29);
  await panel.getByText("material-0.pdf", { exact: true }).waitFor();
  await panel.getByText("material-30.pdf", { exact: true }).waitFor();
  await button(panel, "重试上传").click();
  await panel.getByRole("heading", { name: "材料处理详情" }).waitFor();
  assert.equal(uploads, 32);
  assert.equal(jobs[0].count, 2);
});

test("技术管理员的收件权限受限时显示运行故障和处理入口", async (t) => {
  const { panel, page } = await campus(t, "operator", (name, args, respond) => {
    if (name === "list_jobs") return respond({ detail: "无权访问" }, 403);
    assert.equal(name, "list_review_operations");
    return respond({
      items: [{ job_id: "review-1", attempts: 2, error: "审核任务超时" }],
    });
  });
  await panel.getByText("审核任务超时").waitFor();
  assert.equal(await button(panel, "投递材料").count(), 0);
  await panel.getByRole("link", { name: "前往系统设置处理故障" }).click();
  await page.locator(".sidebar nav[data-current=settings]").waitFor();
});

for (const role of ["teacher", "operator"]) {
  test(`${role} 首页与旧助手共存，重开任务、重试失败项和窄屏键盘操作`, async (t) => {
    const job = {
      job_id: "mcp-" + "a".repeat(32),
      status: "partial",
      purpose: "preview",
      version: 3,
      items: [{ key: "bad", status: "failed", summary: "一份材料处理失败" }],
    };
    const { page, panel } = await campus(t, role, (name, args, respond) => {
      if (name === "list_jobs") return respond({ items: [job] });
      assert.equal(args.job_id, job.job_id);
      if (name === "get_job") return respond(job);
      assert.equal(name, "retry_items");
      job.status = job.items[0].status = "done";
      job.items[0].summary = "材料预览完成";
      return respond(job);
    });
    await page.locator("#innograd-agent").waitFor({ state: "attached" });
    await page.reload();
    const task = panel.getByRole("button", { name: /mcp-aaa/ });
    await task.waitFor();
    for (const width of [1440, 1024, 768, 320]) {
      await page.setViewportSize({ width, height: 850 });
      assert.equal(
        await panel.evaluate((node) => node.scrollWidth <= node.clientWidth),
        true,
      );
    }
    await task.press("Space");
    await panel.getByText("一份材料处理失败").waitFor();
    assert.equal(
      await page.evaluate(() => document.activeElement.id),
      "mcp-detail-title",
    );
    await button(panel, "重试失败项").press("Enter");
    await panel.getByText("材料预览完成").waitFor();
    await button(panel, "返回任务").press("Enter");
    await panel.getByText("暂无未完成任务。").waitFor();
  });
}
