// Run only via learning_browser.py. The short-lived local credentials arrive via stdin.
const assert = require("node:assert/strict");
const { randomBytes } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const [port, keys, writer, shared] = JSON.parse(fs.readFileSync(0, "utf8"));
assert(Number.isInteger(port) && port > 0 && port <= 65535);
const base = "http://127.0.0.1:" + port + "/";

async function post(path, key, body) {
  const response = await fetch(base + "v1/" + path, {
    method: "POST", redirect: "error",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + key },
    body: JSON.stringify(body),
  });
  assert.equal(response.status, 200, path);
  return response.json();
}
const overview = () => post("studio/learning", keys[0], { op: "overview" });
let channel = "codex";
let epoch;
async function send(snippet, expected = "queued", origin = "user") {
  const result = await post("learning", writer, {
    channel, epoch,
    occurred_at: Math.floor(Date.now()/1000),
    event_id: randomBytes(32).toString("hex"),
    items: [{ origin, snippet }],
  });
  assert.equal(result.status, expected === "queue-failure" ? "queued" : expected);
  if (expected === "ignored") {
    assert.equal(result.accepted, 0);
    assert.match(result.epoch, /^[a-f0-9]{32}$/);
    epoch = result.epoch;
  }
  if (expected !== "queued") return;
  await waitForWorker();
}
async function waitForWorker(failed = 0) {
  for (let i = 0; i < 160; i++) {
    const { queue } = await overview();
    if (!queue.running && !queue.queued) {
      assert.equal(queue.failed, failed);
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 80));
  }
  throw Error("worker did not finish");
}

async function exercise(browser) {
  const errors = [];
  const open = async (key, denied = false) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 920 }, reducedMotion: "reduce" });
    page.setDefaultTimeout(6500);
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", r => r.request().url().startsWith(base) ? r.continue() : r.abort());
    await page.addInitScript(k => sessionStorage.setItem("recall-session", k), key);
    await page.goto(base + "#learning");
    await page.locator(denied ? "#dkStatus.dk-error" : '[data-learn="toggle"]').waitFor();
    return page;
  };
  const p = await open(keys[0]);
  const shot = async name => {
    if (!process.env.AGENT_OUT) return;
    fs.mkdirSync(process.env.AGENT_OUT,{ recursive:true });
    await p.screenshot({path:path.join(process.env.AGENT_OUT,"worker-" + name + ".png")});
  };
  const loc = sel => p.locator(sel);
  const act = cmd => loc('[data-learn="' + cmd + '"]');
  const dialog = loc("#learning dialog");
  const ready = () => loc('#learning:not([inert]) [data-learn="toggle"]').waitFor();
  const run = async (cmd, confirm = false) => {
    await act(cmd).click();
    if (confirm) await act("confirm").click();
    await ready();
    assert.equal(await loc("#dkStatus.dk-error").count(), 0);
  };
  const refresh = async () => {
    await loc('#desk [data-d="refresh"]').click();
    await ready();
  };
  const filter = async lane => {
    await loc('[data-lane="' + lane + '"]').click();
    await ready();
  };
  const toggleOn = async () => await act("toggle").getAttribute("aria-checked") === "true";
  assert(!await toggleOn());
  await send("我确认海蓝服务部署在甲机。", "disabled");
  await run("toggle", true);
  assert(await toggleOn());
  await send("我确认海蓝服务部署在甲机。", "disabled");
  await loc('.lm-head [data-learn="clients"]').click();
  assert.equal(await dialog.locator(".lm-client").count(), 1);
  assert.match(await dialog.innerText(), /Sample Writer/);
  assert.doesNotMatch(await dialog.innerText(), /Neighbor|Reader/);
  await act("client-0").click();
  await dialog.locator('[name="channel"][value="codex"]').check();
  await dialog.locator('[name="device"]').fill("演示设备甲");
  await dialog.locator('[type="submit"]').click();
  await run("confirm");
  await loc('.lm-head [data-learn="clients"]').click();
  await act("names-0").click();
  await dialog.locator('[name="computer"]').fill("演示主机");
  await dialog.locator('[name="program"]').fill("Codex Desktop");
  await dialog.locator('[name="agent"]').fill("海蓝助手");
  const saved = p.waitForResponse(r => r.url().endsWith("/studio/learning") && r.request().postDataJSON()?.op === "source_names");
  await dialog.locator('[type="submit"]').click();
  assert((await saved).ok());
  await send("我确认海蓝服务部署在甲机。");
  await send("我确认海蓝服务部署在甲机。");
  await send("更正：海蓝服务的部署位置从甲机改为乙机。");
  await refresh();
  assert.deepEqual((await overview()).items.map(i => i.status), ["updated", "ignored", "added"]);
  assert.match(await loc(".lm-detail").innerText(), /甲机[\s\S]+乙机/);
  assert.match(await loc(".lm-detail").innerText(), /演示设备甲/);
  assert.match(await loc(".lm-detail").innerText(), /海蓝助手/);
  assert.doesNotMatch(await loc(".lm-detail").innerText(), /时间未知/);
  await run("one-undo", true);
  assert.equal((await overview()).items[0].status, "undone");
  await run("one-restore", true);
  assert.equal((await overview()).items[0].status, "restored");
  await loc('.lm-head [data-learn="settings"]').click();
  await dialog.locator('[value="review"]').check();
  await dialog.locator('[type="submit"]').click();
  await run("confirm");
  await send("我确认我的默认语言是中文。");
  await send("我确认我喜欢先看结论。");
  await filter("pending");
  assert.equal(await loc(".lm-item").count(), 2);
  await loc("#lm-all").check();
  await act("approve").click();
  await send("记住：我喜欢使用深色主题。");
  await act("confirm").click();
  await ready();
  assert.match(await loc("#dkStatus").innerText(), /已变化/);
  assert.equal(await loc(".lm-item").count(), 2);
  await loc("#lm-all").check();
  await run("approve", true);
  assert.equal(await loc(".lm-item").count(), 0);
  await filter("history");
  await run("one-undo", true);
  assert.equal((await overview()).items[0].status, "undone");
  // Reassign one credential. Historical event counts must stay with the old device.
  await loc('.lm-head [data-learn="clients"]').click();
  await run("client-0", true);
  await send("我确认东港服务部署在丙机。", "disabled");
  await loc('.lm-head [data-learn="clients"]').click();
  await act("client-0").click();
  await dialog.locator('[name="channel"][value="hermes"]').check();
  await dialog.locator('[name="device"]').fill("演示设备乙");
  await dialog.locator('[type="submit"]').click();
  await run("confirm");
  await send("我确认东港服务部署在丙机。", "disabled");
  channel = "hermes";
  // This compatibility client does not have a paired installation. It must
  // observe a fresh grant before a new turn can use the reassigned device.
  const beforeReassignment = (await overview()).total;
  await send("我确认旧设备最后一次提交的项目为青原。", "ignored");
  assert.equal((await overview()).total, beforeReassignment);
  await send("我确认东港服务部署在丙机。");
  await refresh();
  await loc('.lm-head [data-learn="clients"]').click();
  const counts = dialog.locator(".lm-distribution");
  await shot("sources");
  for (const [label, n] of [["演示主机",6],["海蓝助手",6],["演示设备乙",1],["Codex",6],["Hermes",1]]) {
    assert.equal(await counts.filter({hasText:label}).locator("strong").innerText(), n+" 条");
  }
  await p.keyboard.press("Escape");
  // Restore a non-current active version, undo that restoration, then simulate
  // an intervening manual edit when the old confirmation is already on screen.
  const firstVersion = () => loc(".lm-item").filter({hasText:"海蓝服务"}).last().locator("button").click();
  await firstVersion();
  await act("one-restore_version").click();
  await shot("restore");
  assert.match(await dialog.innerText(), /当前生效 · v4[\s\S]+乙机[\s\S]+目标版本 · v1[\s\S]+甲机/);
  await run("confirm");
  const copy = (await overview()).items[0];
  assert.equal(copy.status,"restored");
  assert.equal(copy.revision,5);
  assert.match(copy.body,/甲机/);
  const {clients,sources} = await overview();
  assert.equal(clients[0].events,7);
  assert.deepEqual(sources.map(s => [s.channel,s.events]), [["codex",6],["hermes",1]]);
  await run("one-undo",true);
  const reverted = (await overview()).items[0];
  assert.equal(reverted.status,"undone");
  assert.equal(reverted.revision,6);
  await firstVersion();
  await act("one-restore_version").click();
  await post("memories",keys[0], {
    id:reverted.note, kind:reverted.kind, title:reverted.title, revision:reverted.revision,
    body:"海蓝服务的部署位置为乙机，已人工复核。",
  });
  await act("confirm").click();
  await ready();
  assert.match(await loc("#dkStatus").innerText(), /已变化/);
  await firstVersion();
  assert.equal(await act("one-restore_version").count(),0);
  assert.equal(await loc(".lm-versions").count(),0);

  // The worker and usage ledger run normally. The provider itself is a local stub.
  const changeModel = async value => {
    await loc('.lm-head [data-learn="settings"]').click();
    await dialog.locator('[value="' + value + '"]').check();
    await dialog.locator('[type="submit"]').click();
    if (value === "flash") assert.match(await dialog.innerText(), /私人信息/);
    await run("confirm");
    assert.equal((await overview()).model,value);
  };
  assert.equal((await overview()).usage.calls, 0);
  await changeModel("flash");
  await send("蓝杉项目的回归测试已通过。","queued","assistant");
  await filter("pending");
  assert.match(await loc(".lm-detail").innerText(), /Flash 建议保留/);
  assert.match(await loc(".lm-detail").innerText(), /助手建议/);
  await shot("pending");
  await send("岩泉项目的回归测试已通过。","queued","assistant");
  await refresh();
  assert.match(await loc(".lm-detail").innerText(), /云端未完成，保留本地候选/);
  assert.equal(await act("one-retry").count(), 0);
  assert.equal((await overview()).items[0].status, "pending");
  assert.equal(await loc(".lm-totals button strong").innerText(), "124 Token");
  assert.match(await loc(".lm-totals").innerText(), /1 次未返回用量/);
  await loc('.lm-totals [data-learn="settings"]').click();
  assert.deepEqual(await dialog.locator(".lm-usage dd").allTextContents(), ["2","97","27","124","1 次"]);
  await shot("usage");
  await p.keyboard.press("Escape");
  await changeModel("rules");
  await loc("#lm-all").check();
  await run("reject", true);
  assert.equal(await loc(".lm-item").count(), 0);
  // Three synthetic encoder failures must not leak internal exception text.
  await send("记住：潮汐项目每周生成汇总报告。","queue-failure");
  await waitForWorker(1);
  await filter("failed");
  assert.match(await loc(".lm-detail").innerText(), /本地提炼连续失败/);
  assert.doesNotMatch(await loc("#learning").innerText(), /internal implementation detail/);
  await shot("retry");
  await run("one-retry", true);
  await waitForWorker();
  await refresh();
  assert.equal(await loc(".lm-item").count(), 0);
  assert.equal((await overview()).items[0].status, "added");
  const denied = await open(shared, true);
  assert.match(await denied.locator("#dkStatus").innerText(), /权限/);
  assert.equal(await denied.locator("#learning .lm-item").count(), 0);
  await denied.close();

  for (const key of keys.slice(1)) {
    const other = await open(key);
    assert.equal(await other.locator('[data-learn="toggle"]').getAttribute("aria-checked"), "false");
    assert.equal(await other.locator(".lm-item").count(), 0);
    assert.doesNotMatch(await other.locator("#learning").innerText(), /演示设备甲|海蓝/);
    await other.locator('.lm-head [data-learn="settings"]').click();
    assert.equal(await other.locator('#learning [value="flash"]').isDisabled(), key === keys[2]);
    assert.equal(await other.locator('#learning [value="rules"]').isChecked(), true);
    await other.close();
  }
  await run("toggle", true);
  assert(!await toggleOn());
  await send("记住：我喜欢使用浅色主题。", "disabled");
  assert.deepEqual(errors, []);
  console.log("Studio grants, source history, review, version locks, model ledger and worker recovery passed.");
}
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try { await exercise(browser); } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
