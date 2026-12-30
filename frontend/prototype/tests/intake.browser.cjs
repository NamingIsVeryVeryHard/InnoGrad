const { openSidebarPage } = require("./open-sidebar-page.cjs");
const { before, after, test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { chromium } = require("playwright");
let server, browser, origin, credentials;

before(async () => {
  const backend = path.resolve(__dirname, "../../../backend");
  const python =
    process.env.INNOGRAD_TEST_PYTHON ||
    path.join(
      backend,
      ".venv",
      process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
    );
  const fixture = path.join(__dirname, "intake_server.py");
  server = spawn(python, [fixture], {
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
  assert.ok(ready, "Intake fixture did not pass its health check: " + stderr);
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

  const page = await context.newPage();
  page.errors = [];
  page.on("pageerror", (err) => page.errors.push(err.message));
  await page.goto(origin + "/prototype/");
  await page.locator("#auth-form [name=username]").fill(username);
  await page.locator("#auth-form [name=password]").fill(credentials[username]);
  await page.locator("#auth-form button").click();
  await page.locator(".campus-masthead").waitFor();
  page.setDefaultTimeout(15_000);
  await openSidebarPage(page, "students");
  await page.locator("[data-action=intake]").click();
  return page;
}

const button = (page, name) =>
  page.locator(".intake").getByRole("button", { name });
async function resume(page, account) {
  assert.deepEqual(page.errors, []);
  await page.context().close();
  const other = await login(account);
  await button(other, /份 ·/).first().click();
  return other;
}
test("teacher resolves namesakes and duplicates after login", async () => {
  let page = await login("teacher");
  const doc = async (name, kind) => ({
    name: name + ".docx",
    mimeType:
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    buffer: await (await page.request.get(origin + "/sample/" + kind)).body(),
  });
  await page
    .locator(".intake input[type=file]")
    .setInputFiles([
      await doc("resume", "resume"),
      await doc("report", "report"),
      await doc("copy", "resume"),
    ]);
  await button(page, "上传并预览").click();
  await button(page, /student1/).waitFor();
  await button(page, /student2/).waitFor();
  page = await resume(page, "teacher");
  await page
    .locator(".intake")
    .getByText("重复材料", { exact: false })
    .first()
    .waitFor();
  assert.equal(await page.locator(".intake section").count(), 3);
  await button(page, /student1/).click();
  await button(page, "确认登记 2 项").click();
  await page
    .locator(".intake")
    .getByText("已登记", { exact: false })
    .first()
    .waitFor();
  assert.deepEqual(page.errors, []);
  await page.context().close();
});
