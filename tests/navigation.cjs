// Open the same navigation drawer that a user opens on compact screens.
module.exports = async function navigate(page, key) {
  const toggle = page.locator("#openMenu");
  await page.locator("#shell").waitFor();
  if (["plans", "limits", "private"].includes(key)) {
    await page.goto(new URL("#" + key, page.url()).href);
    return;
  }
  if (["clients","privacy","account","advanced","daily","retrieval","sota"].includes(key)) {
    if (!await page.locator("#settingsNav").isVisible()) await navigate(page, "settings");
    await page.locator(`#settingsNav [data-cmd="route ${key}"]`).click();
    return;
  }
  if (
    (await toggle.isVisible()) &&
    (await toggle.getAttribute("aria-expanded")) !== "true"
  )
    await toggle.click();
  await page
    .locator(
      key === "settings" ? ".ws-user" : `#rail [data-cmd="route ${key}"]`,
    )
    .click();
};
