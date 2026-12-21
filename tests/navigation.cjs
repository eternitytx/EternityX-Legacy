// Exercise the sidebar and in-page view selectors. Auxiliary screens also
// accept direct links, including old bookmarks from the expanded sidebar.
module.exports = async function navigate(page, key) {
  await page.locator("#shell").waitFor();
  if (["clients", "privacy", "account"].includes(key)) {
    if (!await page.locator("#settingsNav").isVisible()) await navigate(page, "settings");
    return page.locator(`#settingsNav [data-cmd="route ${key}"]`).click();
  }
  if (["limits", "advanced", "daily", "retrieval", "sota", "writing"].includes(key)) {
    await navigate(page, "settings");
    return page.locator(`#settingsBody [data-cmd="route ${key}"]`).first().click();
  }
  if (["list", "map", "atlas"].includes(key)) {
    const switcher = page.locator(`.memory-views [data-cmd="route ${key}"]`);
    if (await switcher.isVisible()) return switcher.click();
  }
  const button = page.locator(key === "settings" ? ".ws-user" : `#rail [data-cmd="route ${key}"]`);
  if (!await button.count()) {
    await page.goto(new URL("#" + key, page.url()).href);
    return;
  }
  const toggle = page.locator("#openMenu");
  if (await toggle.isVisible() && await toggle.getAttribute("aria-expanded") !== "true")
    await toggle.click();
  await button.click();
};
