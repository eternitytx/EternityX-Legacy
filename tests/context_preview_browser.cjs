// Launched by context_preview_browser.py over loopback with a disposable profile.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const [port, token, client, note, expected, access] = JSON.parse(fs.readFileSync(0, "utf8"));
assert(Number.isInteger(port) && port > 0 && port <= 65535);
const base = "http://127.0.0.1:" + port + "/";

async function request(route, method, data) {
  const response = await fetch(base + "v1/" + route, {
    method,
    redirect: "error",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: data && JSON.stringify(data),
  });
  assert.equal(response.status, 200);
}

async function exercise(browser) {
  const errors = [];
  const page = await browser.newPage({ viewport: { width: 1440, height: 920 }, reducedMotion: "reduce" });
  page.setDefaultTimeout(8500);
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", r => r.request().url().startsWith(base) ? r.continue() : r.abort());
  await page.addInitScript(value => sessionStorage.setItem("recall-session", value), token);
  await page.goto(base + "#calls");
  const open = page.getByRole("button", { name: "预览当时的召回片段" });
  const modal = page.locator("#contextPreview");
  const cards = modal.locator("article .bodycopy");
  const close = async () => {
    await page.keyboard.press("Escape");
    await modal.waitFor({ state: "detached" });
  };
  const snap = async name => {
    if (!process.env.AGENT_OUT) return;
    fs.mkdirSync(process.env.AGENT_OUT, { recursive: true });
    await page.screenshot({ path: path.join(process.env.AGENT_OUT, "preview-" + access + "-" + name + ".png") });
  };
  for (const theme of ["a", "b"]) {
    await page.locator('[data-cmd="setTheme ' + theme + '"]').first().click();
    await open.waitFor();
    await snap(theme + "-history");
    await open.click();
    await cards.nth(1).waitFor();
    assert.deepEqual(await cards.allTextContents(), expected);
    assert.equal(await modal.locator("img").count(), 0);
    const text = await modal.innerText();
    assert.match(text, /模型是否采用均未知/);
    assert.match(text, /automatic-v2/);
    assert.match(text, access === "write" ? /读写凭证尾号/ : /只读凭证尾号/);
    assert.match(text, /每条最多 500 字符/);
    assert(!text.includes("省略的段落"));
    assert(!await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]).includes("书房")));
    assert(await page.locator("#modal").evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    await snap(theme + "-complete");
    await close();
  }
  const entries = page.locator(".feed [data-cmd^='showCall ']");
  await entries.last().click();
  await page.getByText(/此记录没有重放元数据/).waitFor();
  assert.equal(await open.count(), 0);
  await entries.nth(1).click();
  await open.click();
  await modal.getByText(/当时返回 0 条/).waitFor();
  await close();
  await entries.first().click();

  let resolve;
  const hold = new Promise(r => { resolve = r; });
  let start;
  const waiting = new Promise(r => { start = r; });
  await page.route("**/v1/studio/context-preview/*", async route => {
    const response = await route.fetch();
    start();
    await hold;
    await route.fulfill({ response });
  }, { times: 1 });
  await open.click();
  await waiting;
  await close();
  const finished = page.waitForResponse(r => r.url().includes("/context-preview/"));
  resolve();
  await finished;
  assert.equal(await modal.count(), 0);
  assert.equal(await page.locator("#modal article").count(), 0);

  await open.click();
  await cards.nth(1).waitFor();
  await request("memories", "POST", { id: note, revision: 1, title: "灯塔分区说明", body: "更改后的内容不应出现。" });
  await modal.getByText(/当前可预览 1 条/).waitFor();
  assert.equal(await cards.count(), 1);
  assert(!(await modal.innerText()).includes("茶室"));
  assert(!(await modal.innerText()).includes("更改后"));
  await snap("partial");
  await request("studio/clients/" + client, "DELETE");
  await modal.getByText(/原凭证或授权已变化/).waitFor();
  assert.equal(await cards.count(), 0);
  await close();
  await page.getByText(/原客户端凭证或权限已变化/).waitFor();
  assert.equal(await open.count(), 0);
  assert.deepEqual(errors, []);
  console.log(access, "Desktop preview, two layouts, exact text, old and empty calls, late response, edit and revocation passed.");
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try { await exercise(browser); } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
