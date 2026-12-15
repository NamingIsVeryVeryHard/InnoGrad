const { openSidebarPage } = require("./open-sidebar-page.cjs");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const { chromium } = require("playwright");

async function downloadJson(page, button) {
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    button.click(),
  ]);
  return JSON.parse(await fs.readFile(await download.path(), "utf8"));
}

async function main() {
  const [credentialsPath, base] = process.argv.slice(2);
  assert.ok(
    credentialsPath && base,
    "Usage: workbench-flows.cjs credentials.json candidateURL",
  );
  const credentials = JSON.parse(await fs.readFile(credentialsPath, "utf8"));
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(8000);
    const requestPaths = [];
    const errors = [];
    page.on("request", (request) =>
      requestPaths.push(new URL(request.url()).pathname),
    );
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`${base}/prototype/`);
    await page.locator("[name=username]").fill(credentials.username);
    await page.locator("[name=password]").fill(credentials.password);
    await page.locator("#auth-form button").click();
    const overview = page.locator(".dashboard-grid");
    const pending = overview.locator(".stack > section").first();
    const rows = pending.locator("[data-action^='record:']");
    await rows.first().waitFor();
    assert.equal(await rows.count(), 4);
    assert.equal(
      await rows.first().getAttribute("data-action"),
      "record:benchmark-0239",
    );
    assert.ok(requestPaths.includes("/api/v1/workbench/summary"));
    assert.ok(!requestPaths.includes("/api/v1/submissions"));
    assert.match(
      await overview.locator(".progress-meta").innerText(),
      /已归档 1 \/ 1 人/,
    );

    await pending.locator('[data-filter="returned"]').click();
    assert.ok(
      (await rows.first().getAttribute("data-action")) ===
        "record:benchmark-0235",
    );
    assert.equal(
      await pending.locator(".table-footer span").last().innerText(),
      "显示 4 / 47",
    );
    await pending.locator('[data-filter="pending"]').click();
    assert.equal(
      await pending.locator(".table-footer span").last().innerText(),
      "显示 4 / 191",
    );
    await pending.locator('[data-filter="all"]').click();
    assert.equal(
      await pending.locator(".table-footer span").last().innerText(),
      "显示 4 / 238",
    );

    const counts = await downloadJson(
      page,
      page.locator('[data-action="export:overview"]'),
    );
    assert.equal(counts.students, 1);
    assert.equal(counts.tasks, 1);
    assert.equal(counts.pending, 191);
    assert.equal(counts.archived, 2);
    assert.ok(!requestPaths.includes("/api/v1/submissions"));

    const dialog = page.locator("#dialog");
    const close = () => dialog.locator(".dialog-head [data-close]").click();
    await rows.first().click();
    const duplicate = dialog.locator('[data-action="record:benchmark-0000"]');
    await duplicate.waitFor();
    assert.match(await duplicate.textContent(), /Benchmark material 0000/);
    await duplicate.click();
    await dialog
      .getByRole("heading", { name: /^Benchmark material 0000 V[15]$/ })
      .waitFor();
    assert.match(await dialog.innerText(), /有效认定 V[15]/);
    await close();
    assert.ok(!requestPaths.includes("/api/v1/submissions"));

    await overview.locator('[data-action^="warning:"]').first().click();
    await dialog.getByText("跟进历史").waitFor();
    await close();

    await openSidebarPage(page, "papers");
    const papers = await downloadJson(
      page,
      page.locator('[data-action="export:papers"]'),
    );
    assert.equal(papers.length, 237);
    assert.ok(
      papers.some(
        (record) =>
          record.id === "benchmark-0002" && record.versions.length === 5,
      ),
    );
    assert.ok(papers.every((record) => Number(record.id.slice(-4)) < 240));

    await openSidebarPage(page, "archives");
    await page
      .getByText(/Benchmark correction outside the first page/)
      .waitFor();
    const [exportRequest] = await Promise.all([
      page.waitForRequest(
        (request) =>
          new URL(request.url()).pathname === "/api/v1/exports" &&
          request.method() === "POST",
      ),
      page.locator('[data-action="export:archives"]').click(),
    ]);
    assert.deepEqual(
      new Set(exportRequest.postDataJSON().submission_ids),
      new Set(["benchmark-0000", "benchmark-0001"]),
    );
    await dialog.getByRole("heading", { name: "归档清单导出" }).waitFor();
    assert.deepEqual(errors, []);
    console.log(
      "Workbench browser flow verified: filters, overview, reminder, duplicate, details, full export, and correction list.",
    );
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
