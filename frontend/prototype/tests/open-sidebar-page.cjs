async function openSidebarPage(page, key) {
  const target = page.locator(`.sidebar .nav[data-page="${key}"]`);
  const group = page
    .locator(".sidebar details")
    .filter({ has: page.locator(`[data-page="${key}"]`) });
  await target.waitFor({ state: "attached" });
  if (
    (await group.count()) &&
    !(await group.evaluate((element) => element.open))
  ) {
    await group.locator("summary").click();
  }
  await target.click();
}

module.exports = { openSidebarPage };
