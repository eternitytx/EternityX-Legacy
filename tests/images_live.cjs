// Real browser and API, synthetic dashboard and deterministic provider response.
"use strict";
const { chromium } = require("playwright");
const fs = require("node:fs"),
  path = require("node:path"),
  assert = require("node:assert/strict");
const [token, reader] = fs.readFileSync(0, "utf8").trim().split("\n");
const { IMAGE_PORT, IMAGE_CASE: tag, IMAGE_OUTPUT } = process.env;
const width = +tag.split("-").at(-1);
const origin = "http://127.0.0.1:" + IMAGE_PORT;

(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  const fixture = await browser.newPage({ viewport: { width: 660, height: 404 } });
  await fixture.setContent(
    '<body style="background:#123987;color:white;padding:32px;font:24px -apple-system,sans-serif"><h2>青松门店　销售排行榜　VIP 4729</h2>' +
      '<ol style="margin-left:260px;line-height:1.8"><li>柚子店　78 台</li><li>桃子店　54 台</li><li>柠檬店　25 台</li></ol>' +
      '<div style="position:absolute;left:58px;top:152px;height:128px;width:128px;border-radius:50%;border:25px solid #66ccff;border-top-color:#ffc023"></div>',
  );
  const file = {
    name: "excluded-filename.png",
    mimeType: "image/png",
    buffer: await fixture.screenshot(),
  };
  await fixture.close();
  const page = await browser.newPage({
    viewport: { width, height: width < 700 ? 844 : 958 },
    hasTouch: width < 700,
    reducedMotion: "reduce",
  });
  const errors = [],
    calls = [];
  let accept = true;
  page.setDefaultTimeout(8500);
  page.on("dialog", (d) => (accept ? d.accept() : d.dismiss()));
  page.on("pageerror", (e) => errors.push(e.name));
  page.on("request", (r) => {
    if (!r.url().startsWith(origin + "/") && !r.url().startsWith("data:")) errors.push("external");
    if (r.url().endsWith("/v1/studio/images")) {
      const body = r.postDataJSON();
      calls.push(body.op);
      if (JSON.stringify(body).includes("excluded-filename")) errors.push("file name");
    }
  });
  const loc = (s) => page.locator(s);
  const cmd = (s) => loc('[data-photo="' + s + '"]');
  const search = loc("#phSearch input");
  async function choose(op) {
    const next = page.waitForEvent("filechooser");
    await cmd(op).first().click();
    await (await next).setFiles(file);
  }
  async function api() {
    const response = await page.request.post(origin + "/v1/images/search", {
      headers: { Authorization: "Bearer " + reader },
      data: { query: "VIP4729" },
    });
    assert.equal(response.status(), 200);
    const { items } = await response.json();
    assert(items.every((it) => !it.thumbnail && !it.image && it.target === "images"));
    return items.length;
  }
  async function capture(name) {
    await page.screenshot({ path: path.join(IMAGE_OUTPUT, tag + "-" + name + ".png") });
    for (const node of ["#images", "#phResults", ".ph-detail", "#phQuestion", "#phAnswer"]) {
      if (await loc(node).isVisible())
        assert(await loc(node).evaluate((e) => e.scrollWidth <= e.clientWidth + 2), "overflow " + node);
    }
  }
  try {
    await page.addInitScript((value) => sessionStorage.setItem("recall-session", value), token);
    await page.goto(origin + "/#images");
    await loc(".ph-empty").waitFor();
    await choose("upload");
    await loc("#phUpload input").fill("青松门店周报");
    await capture("upload");
    await loc("#phUpload button").click();
    await cmd("analyze").waitFor();
    assert(!calls.includes("analyze"));
    assert.equal(await api(), 0);
    accept = false;
    await cmd("analyze").click();
    assert(!calls.includes("analyze"));
    accept = true;
    await cmd("analyze").click();
    await cmd("retry").waitFor();
    await page
      .getByText(/VIP 4729/)
      .first()
      .waitFor();
    assert.equal(await api(), 0);
    await loc("#phQuestion input").fill("第一名比第二名多卖了多少台？");
    await loc("#phQuestion button").click();
    await loc("#phAnswer").waitFor();
    assert.match(await loc("#phAnswer").innerText(), /24 台/);
    await capture("answer");
    await cmd("access").click();
    await loc("[role=switch][aria-checked=true]").waitFor();
    assert.equal(await api(), 1);
    await cmd("access").click();
    await loc("[role=switch][aria-checked=false]").waitFor();
    assert.equal(await api(), 0);
    await cmd("back").click();
    await search.fill("VIP4729");
    await search.press("Enter");
    await page.getByRole("heading", { name: /搜索结果/ }).waitFor();
    await loc("[data-img]").waitFor();
    await capture("keyword");
    await search.fill("");
    await choose("pick");
    await cmd("search").click();
    await page.getByText(/近似副本/).waitFor();
    await capture("reference");
    await loc("[data-img]").click();
    assert.equal(await loc("#phAnswer").isVisible(), false);
    await cmd("delete").click();
    await loc(".ph-empty").waitFor();
    assert.deepEqual(errors, []);
    assert.equal(calls.filter((c) => c === "question").length, 1);
    assert.equal(calls.filter((c) => c === "analyze").length, 1);
    console.log(
      tag,
      "image upload, consent, OCR search, ephemeral question, grant and revoke, similarity, removal OK",
    );
  } catch (e) {
    await capture("error");
    console.error("visible images status", await loc("#phStatus").allTextContents(), calls, errors);
    throw e;
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
