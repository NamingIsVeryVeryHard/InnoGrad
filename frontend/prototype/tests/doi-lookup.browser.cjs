const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

test("DOI lookup is optional and only shows results for the current DOI", async (t) => {
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(3000);
  const requests = [];
  await page.route("https://student.test/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/doi-lookup.js") {
      return route.fulfill({ path: path.join(__dirname, "../doi-lookup.js") });
    }
    if (url.pathname === "/") {
      return route.fulfill({
        contentType: "text/html",
        body: `<form>
          <input name="title" value="My title">
          <label>DOI<input name="doi" value="10.1038/nature12373"></label>
          <button type="submit">Submit</button>
        </form>
        <script type="module">
          import { bindDoiLookup } from "./doi-lookup.js";
          const form = document.querySelector("form");
          form.onsubmit = event => { event.preventDefault(); form.dataset.submitted = "yes"; };
          bindDoiLookup(form);
          bindDoiLookup(form);
        </script>`,
      });
    }
    requests.push(url.pathname + url.search);
    if (requests.length === 1) {
      return route.fulfill({ json: { title: "Public <b>title</b>" } });
    }
    if (requests.length === 2) return route.abort();
    // Leave the last request pending while the student edits the DOI.
  });
  await page.goto("https://student.test/");
  const lookup = page.locator("[data-doi-lookup]");
  const status = page.getByRole("status");
  assert.deepEqual(requests, []);
  await lookup.click();
  await status.filter({ hasText: "Public <b>title</b>" }).waitFor();
  assert.deepEqual(requests, ["/api/v1/doi-lookup?doi=10.1038%2Fnature12373"]);
  assert.equal(await page.locator('[name="title"]').inputValue(), "My title");
  assert.equal(await page.locator("form").getAttribute("data-submitted"), null);
  await lookup.click();
  await status.filter({ hasText: "可继续填写并提交" }).waitFor();
  await lookup.click();
  await page.getByText("Submit").click();
  assert.equal(
    await page.locator("form").getAttribute("data-submitted"),
    "yes",
  );
  await page.locator('[name="doi"]').fill("10.1234/another");
  assert.equal(await status.textContent(), "");
  assert.equal(await lookup.isEnabled(), true);
});
