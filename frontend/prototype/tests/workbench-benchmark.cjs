const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const { chromium } = require("playwright");

const toolbar = ".dashboard-grid .stack > section:first-child";
const firstPending = `${toolbar} tr:has(.badge.amber) [data-action^="record:"]`;
const expectedId = "benchmark-0239";
const count = Number(process.env.WORKBENCH_SAMPLES || 20);

async function measurement(page, base, credentials) {
  await page.goto(`${base}/prototype/`);
  await page.locator("[name=username]").fill(credentials.username);
  await page.locator("[name=password]").fill(credentials.password);
  await page.evaluate(() => {
    document.addEventListener(
      "click",
      (event) => {
        if (!event.target.closest("#auth-form button")) return;
        performance.clearResourceTimings();
        window.workbenchTimes = { start: performance.now() };
        function sample() {
          if (
            document.querySelector("#dialog[open][data-record] .version-list")
          ) {
            window.workbenchTimes.details = performance.now();
          } else {
            requestAnimationFrame(sample);
          }
        }
        requestAnimationFrame(sample);
      },
      { once: true, capture: true },
    );
  });
  await page.locator("#auth-form button").click();
  const { action, x, y } = await page.evaluate(
    (pendingSelector) =>
      new Promise((resolve) => {
        function locate() {
          const button = document.querySelector(pendingSelector);
          if (!button?.getClientRects().length || button.disabled) {
            requestAnimationFrame(locate);
            return;
          }
          button.scrollIntoView({ block: "nearest" });
          const rect = button.getBoundingClientRect();
          const x = rect.left + rect.width / 2;
          const y = rect.top + rect.height / 2;
          if (!button.contains(document.elementFromPoint(x, y))) {
            requestAnimationFrame(locate);
            return;
          }
          window.workbenchTimes.clickable = performance.now();
          button.addEventListener(
            "click",
            () => {
              window.workbenchTimes.opened = performance.now();
            },
            { once: true },
          );
          resolve({ action: button.dataset.action, x, y });
        }
        requestAnimationFrame(locate);
      }),
    firstPending,
  );
  assert.equal(action, `record:${expectedId}`);
  await page.mouse.click(x, y);
  await page.waitForFunction(() => window.workbenchTimes?.details);
  assert.match(
    await page.locator("#dialog .dialog-body > h2").textContent(),
    /^Benchmark material 0239 V[15]$/,
  );
  const detail = JSON.parse(
    await page.locator("#dialog").getAttribute("data-record"),
  );
  assert.equal(detail.id, expectedId);
  assert.ok(await page.locator("#dialog .version-list details").count());
  return page.evaluate(() => {
    const { start, clickable, opened, details } = window.workbenchTimes;
    const requests = performance
      .getEntriesByType("resource")
      .filter(
        (r) =>
          r.startTime >= start &&
          new URL(r.name).pathname.startsWith("/api/v1/"),
      )
      .map((r) => ({
        path: new URL(r.name).pathname + new URL(r.name).search,
        status: r.responseStatus,
        finish: r.responseEnd,
        bytes: r.decodedBodySize,
        appMs: r.serverTiming.find((mark) => mark.name === "app")?.duration,
      }));
    const stages = {};
    for (const [stage, end] of Object.entries({ clickable, details })) {
      const used = requests.filter((r) => r.finish <= end);
      stages[stage] = {
        elapsed: end - start,
        requests: used.length,
        bytes: used.reduce((sum, r) => sum + r.bytes, 0),
        appMs: used.reduce((sum, r) => sum + r.appMs, 0),
        errors: used.filter((r) => r.status >= 400).length,
      };
    }
    return { stages, requests, clickDelay: opened - clickable };
  });
}

async function reset(page) {
  await page.locator("#dialog .dialog-head [data-close]").click();
  await page.locator("[data-action=logout]").click();
  await page.locator("#auth-form").waitFor();
}

function stats(samples) {
  function quantile(values, q) {
    const sorted = [...values].sort((a, b) => a - b);
    return sorted[Math.ceil(q * sorted.length) - 1];
  }
  return Object.fromEntries(
    ["clickable", "details"].map((stage) => {
      const stages = samples.map((sample) => sample.stages[stage]);
      const metrics = Object.fromEntries(
        ["elapsed", "requests", "bytes", "appMs"].map((key) => [
          key,
          {
            p50: quantile(
              stages.map((s) => s[key]),
              0.5,
            ),
            p95: quantile(
              stages.map((s) => s[key]),
              0.95,
            ),
          },
        ]),
      );
      metrics.errors = stages.reduce((sum, s) => sum + s.errors, 0);
      return [stage, metrics];
    }),
  );
}

async function main() {
  const [credentialsPath, ...bases] = process.argv.slice(2);
  if (
    !credentialsPath ||
    !bases.length ||
    bases.length > 2 ||
    !Number.isInteger(count) ||
    count < 1
  ) {
    throw new Error(
      "Usage: workbench-benchmark.cjs credentials.json baselineURL [candidateURL]",
    );
  }
  const credentials = JSON.parse(await fs.readFile(credentialsPath, "utf8"));
  const browser = await chromium.launch();
  const editions = bases.map((base, index) => ({
    base,
    name: index ? "candidate" : "baseline",
    cold: [],
    warm: [],
  }));
  try {
    for (const item of editions) {
      item.context = await browser.newContext();
      item.page = await item.context.newPage();
      await measurement(item.page, item.base, credentials);
      await reset(item.page);
    }
    for (let index = 0; index < count; index++) {
      for (const item of index % 2 ? [...editions].reverse() : editions) {
        const context = await browser.newContext();
        try {
          item.cold.push(
            await measurement(await context.newPage(), item.base, credentials),
          );
        } finally {
          await context.close();
        }
        item.warm.push(await measurement(item.page, item.base, credentials));
        await reset(item.page);
      }
    }
    for (const item of editions) {
      for (const condition of ["cold", "warm"]) {
        assert.equal(
          item[condition]
            .flatMap((s) => s.requests)
            .filter((r) => !Number.isFinite(r.appMs)).length,
          0,
        );
      }
    }
    const result = {
      samplesPerCondition: count,
      browser: browser.version(),
      results: Object.fromEntries(
        editions.map(({ name, cold, warm }) => [
          name,
          { cold: stats(cold), warm: stats(warm) },
        ]),
      ),
    };
    if (process.env.WORKBENCH_OUTPUT) {
      await fs.writeFile(
        process.env.WORKBENCH_OUTPUT,
        JSON.stringify(
          {
            ...result,
            samples: Object.fromEntries(
              editions.map(({ name, cold, warm }) => [name, { cold, warm }]),
            ),
          },
          null,
          2,
        ),
      );
    }
    console.log(JSON.stringify(result, null, 2));
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
