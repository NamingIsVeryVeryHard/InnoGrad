const { openSidebarPage } = require("./open-sidebar-page.cjs");
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { before, after, test } = require("node:test");
const { chromium, expect } = require("playwright/test");

const backend = path.resolve(__dirname, "../../../backend");
let python;
let server, browser, origin, credentials;

before(
  async () => {
    python =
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

async function login(t, viewport = { width: 1120, height: 1000 }) {
  const page = await browser.newPage({ viewport });
  t.after(() => page.close());
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(origin + "/prototype/");
  const form = page.locator("#auth-form");
  await form.locator("[name=username]").fill("student1");
  await form.locator("input[type=password]").fill(credentials.student1);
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

async function capture(page, name, target) {
  const directory = process.env.INNOGRAD_SHOTS;
  if (!directory) return;
  if (target) {
    await target.evaluate((element) =>
      element.scrollIntoView({ block: "center", behavior: "instant" }),
    );
  }
  await page.mouse.move(10, 10);
  await page.screenshot({
    path: path.join(directory, name + ".png"),
    animations: "disabled",
  });
}

function docxFile(name, heading, fields = {}) {
  const buffer = execFileSync(
    python,
    [
      "-c",
      "import sys,json; from app.seed_scenarios import docx_bytes; sys.stdout.buffer.write(docx_bytes(sys.argv[1],json.loads(sys.argv[2])))",
      heading,
      JSON.stringify(fields),
    ],
    { cwd: backend },
  );
  return {
    name,
    mimeType:
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    buffer,
  };
}

function paperFile(name, title, fields) {
  return docxFile(name, "题目：" + title, fields);
}

for (const spec of [
  {
    kind: "patent",
    section: "patents",
    action: "new-patent",
    document: "专利证书",
    role: "patent_certificate",
    fields: {
      title: ["专利名称", "一种水质监测装置"],
      patent_type: ["专利类型", "实用新型"],
      application_number: ["申请号", "CN202620000001.0"],
      applicant: ["申请人", "合成大学"],
      inventors: ["发明人", "演示学生一"],
      application_date: ["申请日", "2026-01-10"],
      grant_number: ["专利号", "ZL202620000001.0"],
      grant_date: ["授权日", "2026-04-06"],
    },
  },
  {
    kind: "competition",
    section: "competitions",
    action: "new-competition",
    document: "获奖证书",
    role: "award_certificate",
    fields: {
      competition_name: ["竞赛名称", "数学建模竞赛"],
      organizer: ["主办单位", "数学学会"],
      award_level: ["获奖等级", "一等奖"],
      award_date: ["获奖日期", "2026-04-06"],
      team_members: ["团队成员", "演示学生一"],
    },
  },
  {
    kind: "exchange",
    section: "exchanges",
    action: "new-exchange",
    document: "邀请函",
    role: "attendance_proof",
    fields: {
      activity_name: ["活动名称", "材料学论坛"],
      location_or_organizer: ["活动地点", "上海"],
      activity_date: ["活动日期", "2026-04-06"],
      end_date: ["结束日期", "2026-04-07"],
      presentation_title: ["报告题目", "材料分析方法"],
    },
  },
  {
    kind: "software_copyright",
    section: "software",
    action: "new-software",
    document: "软件著作权登记证书",
    role: "copyright_certificate",
    fields: {
      software_name: ["软件全称", "图像分析系统"],
      version: ["版本号", "V1.2"],
      copyright_holders: ["著作权人", "演示学生一"],
      registration_number: ["登记号", "2026SR1234567"],
      registration_date: ["登记日期", "2026-04-06"],
    },
  },
  {
    kind: "research_project",
    section: "projects",
    action: "new-project",
    document: "实验报告",
    role: "experiment_report",
    fields: {
      project_name: ["项目名称", "水质监测"],
      project_number: ["项目编号", "HJ-2025-018"],
      approving_institution: ["批准机构", "合成大学科研处"],
      project_start_date: ["项目开始日期", "2025-03-01"],
      project_end_date: ["项目结束日期", "2026-06-30"],
      completion_date: ["完成日期", "2026-04-06"],
    },
  },
]) {
  test(
    `${spec.kind} 首屏上传、自动填写、手动修改与差异核对`,
    { timeout: 45000 },
    async (t) => {
      const page = await login(t, { width: 1366, height: 768 });
      await openSidebarPage(page, spec.section);
      await page.locator(`[data-action="${spec.action}"]`).click();
      const { id } = await write(
        page,
        "/submissions",
        "POST",
        () => page.locator("#modal-form button.primary").click(),
        201,
      );
      const form = page.locator("#edit-form");
      const trigger = form.locator("[data-upload-trigger]");
      const consent = form.getByRole("checkbox", { name: /AI.*可选/ });
      for (const element of [trigger, consent]) {
        await expect(element).toBeVisible();
        await expect(element).toBeInViewport({ ratio: 1 });
      }
      await expect(consent).not.toBeChecked();
      if (spec.kind === "software_copyright") {
        await form
          .locator("[name=registration_status]")
          .selectOption("registered");
      }
      await capture(page, spec.kind + "-upload", trigger);
      const upload = async (file) => {
        const [chooser] = await Promise.all([
          page.waitForEvent("filechooser"),
          trigger.click(),
        ]);
        return write(
          page,
          `/${id}/files`,
          "POST",
          () => chooser.setFiles(file),
          201,
        );
      };
      const fields = Object.fromEntries(Object.values(spec.fields));
      const first = await upload(
        docxFile(spec.document + ".docx", spec.document, fields),
      );
      if (spec.kind === "exchange") {
        await expect(form.locator("[name=activity_name]")).toHaveValue(
          "材料学论坛",
        );
        await form.locator("[name=participation_mode][value=talk]").check();
      }
      const role = form.locator(`select[data-role="${first.id}"]`);
      await expect(role).toHaveValue(spec.role);
      const input = (key) => form.locator(`[name="${key}"]`);
      for (const [key, [, value]] of Object.entries(spec.fields)) {
        await expect(input(key)).toHaveValue(value);
      }
      const [key, [label, original]] = Object.entries(spec.fields)[0];
      const name = input(key);
      await capture(page, spec.kind, name);
      const manual = original + "（修订）";
      await name.fill(manual);
      await role.selectOption("other_proof");
      const second = await upload(
        docxFile("补充材料.docx", "补充材料", { [label]: original }),
      );
      await expect(
        form.locator(`#attachment-analysis [data-field="${key}"]`),
      ).toContainText("补充材料.docx");
      await expect(role).toHaveValue("other_proof");
      await expect(name).toHaveValue(manual);
      const discrepancy = name.locator("..").getByText(/不一致|差异/);
      await expect(discrepancy).toBeVisible();
      await capture(page, spec.kind + "-discrepancy", name);
      await name.fill(original);
      await expect(discrepancy).toBeHidden();
      await name.fill(manual);
      await expect(discrepancy).toBeVisible();
      await form.locator(`[data-remove="${second.id}"]`).click();
      await expect(discrepancy).toBeVisible();
      await form.locator(`[data-remove="${first.id}"]`).click();
      await expect(discrepancy).toBeHidden();
      await expect(name).toHaveValue(manual);
    },
  );
}

for (const [device, viewport] of Object.entries({
  mobile: { width: 390, height: 844 },
  desktop: { width: 1366, height: 768 },
})) {
  test(
    `${device} 首屏可上传论文自动填写，也可手动输入`,
    { timeout: 30000 },
    async (t) => {
      const page = await login(t, viewport);
      if (device === "mobile") await page.locator(".campus-menu").click();
      await openSidebarPage(page, "papers");
      await page.locator("[data-action=new-paper]").click();
      const { id } = await write(
        page,
        "/submissions",
        "POST",
        () => page.locator("#modal-form button.primary").click(),
        201,
      );
      const form = page.locator("#edit-form");
      const headline = form.getByText("上传论文，自动填写", { exact: true });
      const dropzone = form.locator("#upload-dropzone");
      const upload = dropzone.getByRole("button", {
        name: "上传论文",
        exact: true,
      });
      const consent = form.locator("#attachment-use-agent");
      const title = form.locator("[name=title]");
      for (const element of [
        headline,
        upload,
        consent,
        dropzone.getByText("允许将附件中的部分文字发给 AI，辅助识别（可选）", {
          exact: true,
        }),
        title,
      ]) {
        await expect(element).toBeVisible();
        await expect(element).toBeInViewport({ ratio: 1 });
      }
      assert.ok(
        (await headline.boundingBox()).y < (await title.boundingBox()).y,
      );
      // Playwright considers a fully clipped input with a layout box visible.
      await expect(
        form.locator("input[type=file]:visible:not(#attachments)"),
      ).toHaveCount(0);
      const nativeInput = form.locator("#attachments");
      if (await nativeInput.isVisible()) {
        await expect(nativeInput).toHaveCSS("clip-path", "inset(50%)");
      }
      await expect(consent).not.toBeChecked();
      await expect(title).toBeEditable();
      await page.locator("#dialog").evaluate(async (dialog) => {
        const closed = new Promise((resolve) =>
          dialog.addEventListener("close", resolve, { once: true }),
        );
        dialog.close();
        dialog.showModal();
        await closed;
      });
      if (process.env.INNOGRAD_UPLOAD_SHOTS) {
        await page.screenshot({
          path: path.join(process.env.INNOGRAD_UPLOAD_SHOTS, device + ".png"),
          animations: "disabled",
        });
      }
      const [chooser] = await Promise.all([
        page.waitForEvent("filechooser", { timeout: 5000 }),
        upload.press("Enter"),
      ]);
      await chooser.setFiles([]);
      const file = paperFile("拖放论文.docx", "图像分类中的迁移学习", {
        期刊: "合成研究学报",
      });
      const dataTransfer = await page.evaluateHandle(
        ({ name, mimeType, bytes }) => {
          const transfer = new DataTransfer();
          transfer.items.add(
            new File([new Uint8Array(bytes)], name, { type: mimeType }),
          );
          return transfer;
        },
        { name: file.name, mimeType: file.mimeType, bytes: [...file.buffer] },
      );
      await dropzone.dispatchEvent("dragover", { dataTransfer });
      await write(
        page,
        `/${id}/files`,
        "POST",
        () => dropzone.dispatchEvent("drop", { dataTransfer }),
        201,
      );
      await expect(title).toHaveValue("图像分类中的迁移学习");
      await expect(form.locator("[name=journal]")).toHaveValue("合成研究学报");
      await title.fill("手动修改的题目");
      await expect(title).toHaveValue("手动修改的题目");
    },
  );
}

test(
  "论文自动预填、来源核对、冲突处理、本人顺序确认与草稿提交",
  { timeout: 60_000 },
  async (t) => {
    const page = await login(t);
    const oldTitle = "多模态学习中的跨域迁移";
    const newTitle = "多模态学习中的跨域迁移研究";
    const manualTitle = "多模态学习中的跨域迁移方法研究";
    const journal = "合成研究学报";
    const doi = "10.1234/innograd.transfer";
    const authors = "合成合作者\n演示学生一";
    await openSidebarPage(page, "papers");
    await expect(page.locator(".nav[data-page=papers]")).toHaveClass(/active/);
    await capture(
      page,
      "01-choose-type",
      page.locator("[data-action=new-paper]"),
    );
    await page.locator("[data-action=new-paper]").click();
    await capture(page, "01-paper", page.locator("#modal-form"));
    const { id } = await write(
      page,
      "/submissions",
      "POST",
      () => page.locator("#modal-form button.primary").click(),
      201,
    );
    const form = page.locator("#edit-form");
    const input = (field) => form.locator(`[name="${field}"]`);
    const panel = page.locator("#attachment-analysis");
    const candidate = (field) => panel.locator(`[data-field="${field}"]`);
    const upload = (file) =>
      write(
        page,
        `/${id}/files`,
        "POST",
        () => page.locator("#attachments").setInputFiles(file),
        201,
      );
    await expect(panel).toContainText("证明附件");
    await expect(page.locator("#attachment-use-agent")).not.toBeChecked();
    await capture(page, "02-upload-consent", page.locator("#upload-dropzone"));
    const fields = { 期刊: journal, 作者: "合成合作者、演示学生一", DOI: doi };
    const preliminary = await upload(paperFile("初稿.docx", oldTitle));
    await expect(input("title")).toHaveValue(oldTitle);
    await page.locator(`#attached [data-remove="${preliminary.id}"]`).click();
    await expect(input("title")).toHaveValue("");
    await expect(panel).not.toContainText("初稿.docx");
    await upload(paperFile("论文全文.docx", oldTitle, fields));
    await expect(input("title")).toHaveValue(oldTitle);
    await expect(input("journal")).toHaveValue(journal);
    await expect(input("authors")).toHaveValue(authors);
    await expect(input("doi")).toHaveValue(doi);
    await expect(input("author_order")).toHaveValue("");
    await expect(candidate("title")).toContainText("论文全文.docx");
    await expect(candidate("title")).toContainText(/第\s*1\s*段/);
    await expect(candidate("title")).toContainText("题目：" + oldTitle);
    await capture(page, "03-prefill", input("title"));
    await expect(candidate("title")).toContainText("已自动预填");
    await expect(
      candidate("title").getByRole("button", { name: "撤销预填" }),
    ).toBeVisible();
    await expect(
      candidate("title").getByRole("button", { name: "忽略" }),
    ).toHaveCount(0);
    await form.getByRole("button", { name: "核对识别结果" }).click();
    await expect(panel).toBeFocused();
    await capture(page, "03-source", candidate("title"));
    await input("journal").fill("");
    await input("doi").fill("");
    await expect(input("journal")).toHaveValue("");
    await expect(input("doi")).toHaveValue("");
    const bulk = panel.getByRole("button", { name: /一键/ });
    await expect(bulk).toContainText("（2）");
    await capture(page, "04-adopt", bulk);
    await bulk.click();
    await expect(input("journal")).toHaveValue(journal);
    await expect(input("doi")).toHaveValue(doi);
    await expect(input("author_order")).toHaveValue("");
    await expect(bulk).toBeHidden();
    await capture(page, "04-confirmed", candidate("journal"));
    await input("title").fill(manualTitle);
    const second = await upload(paperFile("录用通知.docx", newTitle));
    await expect(form.locator(`select[data-role="${second.id}"]`)).toHaveValue(
      "acceptance_proof",
    );
    await expect(candidate("title")).toContainText("冲突");
    await expect(candidate("title")).toContainText(newTitle);
    await expect(input("title")).toHaveValue(manualTitle);
    await input("title").fill("");
    await input("doi").fill("");
    await expect(bulk).toContainText("（1）");
    await capture(page, "05-conflict", candidate("title"));
    await bulk.click();
    await expect(input("title")).toHaveValue("");
    await expect(input("doi")).toHaveValue(doi);
    await candidate("title")
      .getByRole("button", { name: "定位填写位置" })
      .click();
    await expect(input("title")).toBeFocused();
    await input("title").fill(newTitle);
    await capture(page, "06-resolution", input("title"));
    await page.locator(`#attached [data-remove="${second.id}"]`).click();
    await expect(candidate("title")).not.toContainText("录用通知.docx");
    await expect(input("title")).toHaveValue(newTitle);
    await candidate("title").getByRole("button", { name: "忽略" }).click();
    await expect(
      candidate("title").getByRole("button", { name: "采用" }),
    ).toBeHidden();
    await expect(input("author_order")).toHaveValue("");
    await capture(page, "07-adopt-order", candidate("author_order"));
    await candidate("author_order")
      .getByRole("button", { name: /采用|确认/ })
      .click();
    await expect(input("author_order")).toHaveValue("2");
    await input("author_identity").selectOption("other_author");
    await input("publication_status").selectOption("published");
    await input("publication_date").fill("");
    await input("contribution").fill("设计跨域迁移实验并分析结果");
    await page.locator("#attached select").selectOption("paper_fulltext");
    await capture(page, "07-author", input("author_order"));
    await write(
      page,
      `/${id}/draft`,
      "PATCH",
      () => form.locator("[value=draft]").click(),
      200,
    );
    await expect(page.locator("#dialog")).toBeHidden();
    await page.reload();
    await openSidebarPage(page, "papers");
    const record = page.locator(`[data-action="record:${id}"]`);
    await capture(page, "08-draft", record);
    await record.click();
    await page.locator(`[data-action="edit:${id}"]`).click();
    await expect(panel).toContainText(oldTitle);
    await expect(input("title")).toHaveValue(newTitle);
    await expect(input("journal")).toHaveValue(journal);
    await expect(input("doi")).toHaveValue(doi);
    await expect(input("authors")).toHaveValue(authors);
    await expect(input("author_order")).toHaveValue("2");
    await expect(input("publication_date")).toHaveValue("");
    await expect(page.locator("#attached")).toContainText("论文全文.docx");
    await expect(page.locator("#attached")).not.toContainText("录用通知.docx");
    await capture(page, "08-reopened", input("title"));
    await write(
      page,
      `/${id}/submit`,
      "POST",
      () => form.locator("[value=submit]").click(),
      202,
    );
    const receipt = page.locator(".submit-receipt");
    await expect(receipt).toContainText("已正式提交");
    await capture(page, "09-receipt", receipt);
  },
);

test(
  "移除附件后丢弃迟到的候选，损坏文件可原位重传",
  { timeout: 45000 },
  async (t) => {
    const page = await login(t);
    await openSidebarPage(page, "papers");
    await page.locator("[data-action=new-paper]").click();
    const { id } = await write(
      page,
      "/submissions",
      "POST",
      () => page.locator("#modal-form button.primary").click(),
      201,
    );
    const panel = page.locator("#attachment-analysis");
    const title = page.locator('#edit-form [name="title"]');
    await title.fill("我的手稿");
    const form = page.locator("#edit-form");
    const journal = form.locator("[name=journal]");
    const authors = form.locator("[name=authors]");
    const doi = form.locator("[name=doi]");
    await journal.fill("手填期刊");
    await authors.fill("演示学生一");
    await doi.fill("10.1234/manual");
    await doi.fill("");
    const broken = {
      name: "破损.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.from("%PDF-1.7 truncated"),
    };
    const upload = (file) =>
      write(
        page,
        `/${id}/files`,
        "POST",
        () => page.locator("#attachments").setInputFiles(file),
        201,
      );
    let release;
    const hold = new Promise((resolve) => {
      release = resolve;
    });
    const pending = new Promise((resolve) => {
      page.route(
        "**/api/v1/files/*/analysis",
        async (route) => {
          resolve();
          await hold;
          await route.fulfill({
            json: {
              status: "ready",
              candidates: [
                {
                  field: "title",
                  value: "过期标题",
                  quote: "旧附件",
                  page_number: 1,
                },
              ],
            },
          });
        },
        { times: 1 },
      );
    });
    const old = await upload({ ...broken, name: "旧版.pdf" });
    await pending;
    await page.locator(`#attached [data-remove="${old.id}"]`).click();
    await upload(broken);
    release();
    await expect(panel).toContainText("重新上传");
    await expect(panel).toContainText("破损.pdf");
    await expect(panel).not.toContainText("过期标题");
    await capture(page, "10-failure", panel);
    const chooser = page.waitForEvent("filechooser");
    await panel.getByRole("button", { name: "重新上传" }).click();
    await (
      await chooser
    ).setFiles(
      paperFile("修订稿.docx", "修订后的论文题目", {
        期刊: "合成研究学报",
        作者: "合成合作者、演示学生一",
        DOI: "10.1234/revised",
      }),
    );
    await expect(page.locator("#attached")).toContainText("修订稿.docx");
    await expect(page.locator("#attached")).not.toContainText("破损.pdf");
    await expect(panel).toContainText("修订后的论文题目");
    await capture(page, "11-reupload", panel.locator('[data-field="title"]'));
    await expect(title).toHaveValue("我的手稿");
    await expect(journal).toHaveValue("手填期刊");
    await expect(authors).toHaveValue("演示学生一");
    await expect(doi).toHaveValue("");
    await doi.fill("10.1234/manual");
    await panel
      .locator('[data-field="doi"]')
      .getByRole("button", { name: "采用" })
      .click();
    await expect(doi).toHaveValue("10.1234/revised");
    await page.locator("#attached [data-remove]").click();
    await expect(panel).not.toContainText("修订稿.docx");
    await expect(title).toHaveValue("我的手稿");
    await expect(journal).toHaveValue("手填期刊");
  },
);
