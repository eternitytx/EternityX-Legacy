const navigate = require("./navigation.cjs");
// Drive the real service, including the dispatch and verification worker. The model is synthetic.
const fs = require("node:fs"),
  assert = require("node:assert/strict"),
  path = require("node:path");
const { chromium } = require("playwright");
const { AGENT_OUT: out, AGENT_CASE: tag, AGENT_PORT: port } = process.env;
const width = Number(tag.split("-").at(-1)),
  mobile = width < 700;
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  const page = await browser.newPage({
    viewport: { width, height: mobile ? 844 : 960 },
    hasTouch: mobile,
    reducedMotion: "reduce",
  });
  const origin = "http://127.0.0.1:" + port;
  const errors = [];
  page.setDefaultTimeout(6800);
  page.on("dialog", (d) => d.accept());
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (!r.url().startsWith(origin + "/")) errors.push("unexpected external request");
  });
  page.on("response", (r) => {
    if (r.status() >= 400) errors.push([r.status(), new URL(r.url()).pathname]);
  });
  const loc = (s) => page.locator(s),
    d = (k) => loc('#desk [data-d="' + k + '"]').first(),
    f = (k) => loc('#desk [data-form="' + k + '"]');
  async function ready() {
    await loc("#dkPanel > *").first().waitFor();
    await page.waitForFunction(() => !document.querySelector("#desk")?.inert);
  }
  async function nav(k) {
    if (k === "atlas" || k === "events") {
      await navigate(page, k === "atlas" ? "atlas" : "desk");
      if (k === "events") await loc('#dkPanel [data-value="events"]').click();
      await ready();
      return;
    }
    const group = {home:"desk", jobs:"desk", stats:"desk", graph:"atlas", life:"atlas", share:"conflicts", policy:"conflicts", access:"conflicts"}[k] || k;
    if (!(await loc('#desk nav [data-value="' + k + '"]').count())) await navigate(page,group);
    await loc('#desk nav [data-value="' + k + '"]').click();
    await ready();
  }
  async function click(k) {
    await d(k).click();
    await ready();
  }
  async function submit(k) {
    await f(k).locator("button:not([type=button])").first().click();
    await ready();
  }
  async function shot(k) {
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: path.join(out, tag + "-" + k + ".png") });
    assert.equal(await loc("#dkPanel").evaluate((el) => el.scrollWidth > el.clientWidth + 2), false, k);
  }
  try {
    await page.addInitScript(
      (t) => sessionStorage.setItem("recall-session", t),
      fs.readFileSync(0, "utf8"),
    );
    await page.goto(origin + "/#desk");
    await ready();
    await shot("home");
    await nav("jobs");
    await f("goal").locator("input").fill("核对新目录");
    await f("goal").locator("input").press("Enter");
    await page.getByText("核对新目录", { exact: true }).waitFor();
    await click("finish");
    await nav("atlas");
    await click("preview");
    await click("apply");
    await loc(".dk-tree").waitFor();
    await page.getByText(/已隐藏详情/).first().waitFor();
    assert(!(await loc("#dkPanel").textContent()).includes("example.invalid"));
    const original = loc('[data-d="original"]').first();
    await original.click();
    assert((await loc("#dkPanel").textContent()).includes("https://example.invalid/plan"));
    await original.click();
    assert(!(await loc("#dkPanel").textContent()).includes("example.invalid"));
    await shot("atlas");
    await nav("jobs");
    await click("run");
    await nav("graph");
    await shot("graph");
    await nav("life");
    await shot("life");
    await nav("conflicts");
    await shot("conflicts");
    await nav("share");
    await click("grant");
    await shot("share");
    await nav("policy");
    await click("evaluate");
    await nav("access");
    await f("automation").locator("[name=cloud]").check();
    await submit("automation");
    await loc("#dkClientAccess > summary").click();
    await click("grantClient");
    await shot("access");
    await click("startList");
    await f("startup").locator("[name=note]").selectOption({label: "每周备份 · v1"});
    await submit("startup");
    assert.match(await loc("#dkStartup").innerText(), /待确认.*每周备份/);
    assert.match(await loc("#dkStartup").innerText(), /周五备份/);
    await shot("startup-preview");
    await click("startPin");
    assert.match(await loc("#dkStartup").innerText(), /已固定 1\/4/);
    await loc("#dkStartup details summary").first().click();
    await click("startRemove");
    assert.match(await loc("#dkStartup").innerText(), /已固定 0\/4/);
    await click("startClose");
    await click("grantClient");
    await nav("chat");
    await f("ask").locator("textarea").fill("每周备份");
    await f("ask").locator("[name=depth]").selectOption("smart");
    await f("ask").locator("[name=cloud]").check();
    await submit("ask");
    await loc(".dk-talk article").first().waitFor();
    const details = loc(".dk-talk article details").filter({ has: page.getByText("检索过程", { exact: true }) });
    await details.first().locator("summary").click();
    const trace = await details.first().innerText();
    assert.match(trace, /智能/);
    assert.match(trace, /共核对 \d+ 次，排除 \d+ 次/);
    assert.match(trace, /返回 [1-8] 条（直接依据/);
    await shot("chat");
    assert.match(await loc(".dk-talk").innerText(), /周五备份/);
    await f("ask").locator("textarea").fill("复核工单 TS-961134");
    await f("ask").locator("[name=depth]").selectOption("fast");
    await submit("ask");
    await loc(".dk-talk article").nth(1).waitFor();
    await details.last().locator("summary").click();
    assert.match(await details.last().innerText(), /没有可引用的依据，返回 0 条/);
    assert.match(await details.last().innerText(), /极速/);
    await shot("chat-empty");
    await nav("stats");
    await loc("#dkPanel").getByText(/360/).first().waitFor();
    await shot("stats");
    await nav("events");
    await shot("events");
    assert.deepEqual(errors, []);
    console.log(tag, "verified");
  } catch (e) {
    console.error(errors, await loc("#dkStatus").allTextContents());
    await page.screenshot({ path: path.join(out, tag + "-error.png") });
    throw e;
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
