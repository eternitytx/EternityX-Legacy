// Run through automation_browser.py. Only the temporary service is reachable.
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const [port, keys] = JSON.parse(fs.readFileSync(0, "utf8"));
assert(Number.isInteger(port) && port > 0 && port < 65536);
const base = "http://127.0.0.1:" + port + "/";
const out = process.env.AGENT_OUT;
if (out) fs.mkdirSync(out, { recursive: true });

async function request(op, extra = {}, index = 0, status = 200, endpoint = "automation") {
  const response = await fetch(base + "v1/studio/" + endpoint, {
    method: "POST", redirect: "error",
    headers: { Authorization: "Bearer " + keys[index], "Content-Type": "application/json" },
    body: JSON.stringify({ op, ...extra }),
  });
  assert.equal(response.status, status, op);
  return response.json();
}
const overview = () => request("overview");

async function until(condition) {
  for (let n = 0; n < 100; n++) {
    const d = await overview();
    if (condition(d)) return d;
    await new Promise(resolve => setTimeout(resolve, 60));
  }
  throw Error("Worker did not reach the expected state");
}

async function exercise(browser) {
  const errors = [], writes = [], geometry = [];
  async function open(idx = 0) {
    const tab = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce" });
    tab.setDefaultTimeout(5500);
    tab.on("pageerror", e => errors.push(e.message));
    tab.on("dialog", d => d.accept());
    await tab.route("**/*", r => {
      const q = r.request();
      if (!q.url().startsWith(base)) {
        errors.push("external request");
        return r.abort();
      }
      if (q.url().endsWith("/studio/automation")) {
        const body = q.postDataJSON();
        assert(!Object.hasOwn(body, "owner") && !Object.hasOwn(body, "project"));
        if (!["overview", "suggestions", "preview"].includes(body.op)) writes.push(body);
      }
      return r.continue();
    });
    await tab.addInitScript(key => sessionStorage.setItem("recall-session", key), keys[idx]);
    await tab.goto(base + "#home");
    await tab.locator("#wsDetails > summary").click();
    await tab.locator("#wsAutomation .au-mode").waitFor();
    return tab;
  }
  const p = await open();
  const loc = s => p.locator(s);
  async function shot(name) {
    await p.mouse.move(1, 1);
    await p.evaluate(() => document.fonts.ready);
    const frames = await p.evaluate(() => {
      const nodes = document.querySelectorAll("html, #page, #desk, #wsAutomation, .au-columns, .au-mode, .au-dialog, .au-options, .au-scroll, .au-buttons, .au-source, .au-connection, .au-queue, .pd-handoff, .pd-change, .au-phases, #auBatches, .au-evidence, #learning, .lm-queue, .lm-detail, .lm-tools, .lm-dialog-body, .lm-advanced, .lm-columns, dialog[open], .au-options label, .au-options input, .au-buttons button");
      return Array.from(nodes).filter(n => n.getBoundingClientRect().width).map(n => {
        const { x, y, width, height } = n.getBoundingClientRect();
        return [n.id || n.className || n.tagName, ...[x, y, width, height].map(Math.round), n.scrollWidth - n.clientWidth];
      });
    });
    if (out) {
      await p.screenshot({ path: path.join(out, name + ".png") });
      fs.writeFileSync(path.join(out, name + ".txt"), await p.locator("body").innerText());
    }
    geometry.push({ name, frames });
    for (const frame of frames) assert(frame[5] <= 2, name + " overflow " + frame.join(","));
  }
  const button = (key, root = "") => loc(root + '[data-cmd="' + key + '"]');
  async function details() {
    const closed = loc("#wsDetails:not([open]) > summary");
    if (await closed.count()) await closed.click();
  }
  const theme = async key => { await p.evaluate(t => setTheme(t), key); await details(); };
  async function nav(key) {
    await require("./navigation.cjs")(p,key);
    if (key === "home") await details();
  }
  async function verifyEffect(batch, view, expected) {
    const job = await batch.getAttribute("data-batch");
    await batch.locator('[data-review-batch="accept"]').click();
    const link = loc('[data-cmd="reviewEffect ' + view + " " + job + '"]');
    await link.waitFor();
    assert.equal((await overview()).managed.accepted, 1);
    await link.click();
    const effect = loc(".au-effect");
    await effect.waitFor();
    assert.match(await effect.innerText(), expected);
    const num = view === "graph" ? 2 : 1;
    assert.equal(await effect.locator("blockquote").count(), num);
    const result = await request("evolution.overview", {}, 0, 200, "caretaker");
    assert(result.reviewed.some(i => i.job === job));
    for (const index of [1, 2]) {
      const peer = await request("evolution.overview", {}, index, 200, "caretaker");
      assert(!JSON.stringify(peer).includes(job));
    }
    if (view === "graph") {
      assert.equal(await loc('[name="edge"]').inputValue(), "reviewed_relation");
      const edge = result.edges.find(e => e.job === job);
      assert.equal(edge.direction, "undirected");
      assert.equal(edge.trust, "unverified");
      assert.match(await loc(".dk-leaves").innerText(), /已采纳的关系线索/);
      assert.match(await loc("#dkPanel").innerText(), /↔/);
    } else {
      assert(result.items.some(i => i.classifications?.some(c => c.job === job)));
      await loc('.dk-entry [data-cmd="reviewEffect life ' + job + '"]').waitFor();
    }
    await shot(view === "graph" ? "a-relation" : "b-classification");
    await button("route batches", ".au-effect ").click();
    await batch.locator('[data-review-batch="undo"]').waitFor();
    assert.equal(await batch.getAttribute("data-batch"), job);
    return job;
  }
  async function undoEffect(batch, job, view) {
    await batch.locator('[data-review-batch="undo"]').click();
    await loc("#dkStatus").filter({ hasText: "已撤销采纳" }).waitFor();
    assert.equal((await overview()).managed.undone, 1);
    const result = await request("evolution.overview", {}, 0, 200, "caretaker");
    assert(!result.reviewed.some(i => i.job === job));
    assert(!result.edges.some(i => i.job === job));
    assert(!result.items.some(i => i.classifications?.some(c => c.job === job)));
    await nav("atlas");
    await loc('#desk nav [data-value="' + view + '"]').click();
    await loc(view === "graph" ? ".dk-map" : ".dk-layers").waitFor();
    assert.equal(await loc('.au-effect, [data-cmd$=" ' + job + '"]').count(), 0);
    assert.doesNotMatch(await loc("#dkPanel").innerText(), /已采纳的关系线索|查看分类参考/);
    await shot(view === "graph" ? "a-relation-undone" : "a-classification-undone");
  }
  const mode = key => loc('[name="mode"][value="' + key + '"]').check();
  const use = key => loc('[name="provider"][value="' + key + '"]');
  const apply = loc(".au-buttons .primary");
  const existing = loc('.au-grant [name="existing"]');
  async function openMode() {
    if (!await loc("#settingsNav").isVisible()) await nav("settings");
    await button("automation","#agentConsole ").click();
  }
  async function hold(paused) {
    await nav("settings");
    const toggle = loc('[data-setting="suspend"]');
    await toggle.click();
    await toggle.filter({hasText:paused ? "恢复" : "暂停后台"}).waitFor();
    const current = await overview();
    assert.equal(current.suspended,paused);
    assert.equal(writes.at(-1).op,"suspend");
    assert.equal(writes.at(-1).paused,paused);
    await nav("home");
    return current;
  }
  async function switchTo(key) {
    await openMode();
    await mode(key);
    await apply.click();
    await loc("#modal").waitFor({ state: "hidden" });
    await nav("home");
    await loc("#wsAutomation .au-mode").waitFor();
    assert.equal((await overview()).mode, key);
    const commit = writes.at(-1);
    assert.equal(commit.op, "apply");
    assert.equal(commit.consent, true);
    assert.deepEqual(commit.providers, []);
    assert.deepEqual(commit.sources, []);
    assert.equal(commit.existing, false);
  }
  const lane = key => loc('[data-lane="' + key + '"]');
  const op = key => loc('[data-learn="' + key + '"]');
  const selected = () => loc('.lm-list button[aria-pressed="true"]').innerText();
  async function completeLearning(key) {
    await op(key).click();
    await op("confirm").click();
    await loc('#learning:not([inert]) .lm-queue').waitFor({ state: "attached" });
    assert.equal(await loc("#dkStatus.dk-error").count(), 0);
  }
  async function checkVerification(initial) {
    // One historical rejection with settled usage, plus an unrelated unknown call.
    const d = structuredClone(initial);
    const row = { job: "a".repeat(32), state: "failed", provider: "flash", task: "organize",
      route: "semantic", trigger: "historical", reason: "evidence", updated: new Date().toISOString(),
      model: "deepseek-v4-1-flash-261017",
      usage: { input_tokens: 140, output_tokens: 40, total_tokens: 180 }, elapsed_ms: 115, wait_ms: 10 };
    Object.assign(d.managed, { failed: 1, reasons: { evidence: 1 }, recent: [row] });
    d.mode = "managed";
    const endpoint = "**/studio/automation";
    await p.route(endpoint, r => r.request().postDataJSON().op === "overview" ? r.fulfill({json:d}) : r.fallback());
    try {
      await p.reload();
      const status = loc("#wsAutomation .au-lines");
      await status.getByText(/核验未采纳/).waitFor();
      assert.match(await status.innerText(), /处理中 0 · 排队 0 · 失败记录 1[\s\S]*核验未采纳 1 批 · 用量已结算 · 不重发/);
      assert.match(await status.innerText(), /已知 180 Token，1 次用量未知/);
      await shot("a-verification-home");
      await button("route jobs", "#wsAutomation ").click();
      await loc(".au-verification").waitFor();
      assert.match(await loc(".au-queue").innerText(), /存量整理[\s\S]*原文核验未通过[\s\S]*本次用量已结算/);
      assert.equal(await loc("[data-replay]").count(), 0);
      assert.match(await loc(".au-verification").innerText(), /无需重新提交.*不会因重发再次计费/);
      await shot("a-verification-queue");
      const [missing, outside, other] = await p.evaluate(data => {
        const { home, queue } = window.recallAutomation;
        data.managed.recent[0].usage = {};
        const missing = home(data) + queue(data);
        data.managed.recent = [];
        const outside = home(data) + queue(data);
        data.managed.reasons = { auth: 1, timeout: 1 };
        data.managed.unknown = 1;
        return [missing, outside, home(data) + queue(data)];
      }, d);
      assert.match(missing, /本次用量待确认/);
      assert.doesNotMatch(missing + outside, /用量已结算/);
      assert.match(outside, /核验未采纳 1 批/);
      assert.match(other, /有结果待确认/);
      assert.doesNotMatch(other, /核验未采纳|用量已结算|不重发/);
    } finally {
      await p.unroute(endpoint);
      await p.goto(base + "#home");
      await p.reload();
      await loc("#wsDetails > summary").click();
      await loc("#wsAutomation .au-mode").waitFor();
    }
  }
  try {
    const initial = await overview();
    assert.equal(initial.mode, "legacy");
    assert.deepEqual(initial.existing, { eligible: 1, authorized: 0 });
    assert.deepEqual([initial.learning.pending, initial.learning.conflicts], [2, 1]);
    assert.equal(initial.usage.total_tokens, null);
    assert.equal(initial.usage.known_tokens, 180);
    const home = await loc("#wsAutomation").innerText();
    assert.match(home, /已知 180 Token，1 次用量未知/);
    assert.match(home, /2 条，含冲突 1 条/);
    assert.match(home, /相同内容已记录/);
    assert.match(home, /青枫.*验收.*已测试/);
    assert(!home.includes("邻居私有样本"));
    await shot("a-home");
    await checkVerification(initial);
    await loc('#wsAutomation [data-cmd^="projectChange "]').click();
    await loc("#milestones .milestone").first().waitFor();
    assert.equal(await loc("#topics").inputValue(), "青枫");
    assert.equal(await loc("#branches").inputValue(), "验收");
    assert.equal(await loc("#branches option[value=备用]").count(), 1);
    assert.match(await loc("#milestones").innerText(), /已测试/);
    assert.doesNotMatch(await loc("#milestones").innerText(), /备用分支只做方案记录/);
    await shot("a-project");
    await nav("home");
    await button("automationScope", "#wsAutomation ").click();
    await loc(".au-connection").first().waitFor();
    assert.match(await loc(".au-dialog").innerText(), /设备快照.*待投递 2/);
    await shot("a-sources");
    await p.keyboard.press("Escape");
    await loc('.au-recent [data-cmd="learning all ' + initial.learning.items[2].id + '"]').click();
    await loc(".lm-detail").waitFor();
    const detail = await loc(".lm-detail").innerText();
    for (const s of ["乙机", "Codex Desktop", "开发助手", "甲机", "v2", "来源片段"])
      assert(detail.includes(s), s);
    const current = await selected();
    await shot("a-learning");
    await theme("b");
    assert.equal(await selected(), current);
    await shot("b-learning");
    await button("historyFor " + initial.learning.items[2].note, ".lm-detail ").click();
    await loc(".version").first().waitFor();
    assert.equal(await loc(".version").count(), 2);
    await shot("b-history");
    await p.keyboard.press("Escape");
    await lane("pending").click();
    await loc(".lm-item").filter({ hasText: "冲突待审" }).locator("button").click();
    await loc('[data-pick="0"]').check();
    await theme("a");
    assert(await loc('[data-pick="0"]').isChecked());
    assert.equal(await lane("pending").getAttribute("aria-pressed"), "true");
    assert.match(await selected(), /冲突待审/);
    await shot("a-conflict");
    await completeLearning("one-reject");
    assert.equal((await overview()).learning.conflicts, 0);
    await nav("home");
    await openMode();
    await mode("managed");
    assert(!await use("flash").isChecked());
    assert(!await use("astra").isChecked());
    assert(!await existing.isChecked());
    await use("flash").check();
    await use("astra").check();
    await loc(".au-grant summary").click();
    for (const source of await loc('.au-grant [name="source"]').all()) await source.check();
    await loc(".au-grant summary").click();
    await loc(".au-buttons .primary:enabled").waitFor();
    assert.match(await apply.innerText(), /SOTA、Flash.*2 个来源/);
    await existing.check();
    await loc(".au-buttons .primary:enabled").waitFor();
    assert.match(await apply.innerText(), /SOTA、Flash.*2 个来源和 1 条存量记忆/);
    await shot("a-consent");
    // Independent session changes generation after preview. No stale grant can succeed.
    const scope = { mode: "paused", sources: [], providers: [] };
    const pre = await request("preview", scope);
    await request("apply", { ...scope, fingerprint: pre.fingerprint, consent: true });
    await apply.click();
    await loc(".au-warning").waitFor();
    assert.match(await loc(".au-preview").innerText(), /已变化/);
    await shot("a-stale");
    assert.equal((await overview()).mode, "paused");
    await p.keyboard.press("Escape");
    await switchTo("local");
    const local = await until(d => d.events.history_done && !d.events.running && !d.events.queued);
    assert.equal(local.usage.calls, initial.usage.calls);
    assert.equal(local.replayable.length, 1);
    await button("route jobs", "#wsAutomation ").click();
    await loc("[data-replay]").waitFor();
    assert.match(await loc(".au-queue").innerText(), /可手动重放的本地任务/);
    assert.equal(await loc(".au-verification").count(), 0);
    await shot("a-replay");
    await loc("[data-replay]").click();
    const retried = await until(d => d.events.replays === 1 && !d.events.running && !d.events.queued);
    assert.equal(retried.events.failed, 0);
    await loc("#dkStatus").filter({ hasText: "本地任务已重新排队" }).waitFor();
    await nav("home");
    await button("route batches", "#wsAutomation ").filter({hasText:"待核对"}).click();
    const pair = loc("[data-batch]").filter({ hasText: "可能重复" }).first();
    const localJob = await verifyEffect(pair, "graph", /蓝色封面每本装订三十页/);
    await undoEffect(pair, localJob, "graph");
    await nav("home");
    await nav("account");
    await loc('#settings [name="mode"][value="light"]+span').click();
    await loc("#settings .primary").click();
    await loc("#settings [role=status]").filter({hasText:"已保存"}).waitFor();
    await nav("home");
    await theme("b");
    await openMode();
    await mode("managed");
    await use("flash").check();
    await loc(".au-grant summary").click();
    await loc('.au-grant label').filter({ hasText: "个人助手" }).locator("input").check();
    await loc('.au-grant label').filter({ hasText: "开发助手" }).locator("input").uncheck();
    await loc(".au-buttons .primary:enabled").waitFor();
    assert.match(await apply.innerText(), /允许 Flash 处理 1 个来源/);
    await shot("b-consent");
    await apply.click();
    await loc("#modal").waitFor({ state: "hidden" });
    const managed = await until(d => d.mode === "managed" && d.managed.pending && d.events.history_done && !d.events.running && !d.events.queued &&
        !d.managed.running && !d.managed.queued);
    assert.equal(managed.connections.filter(c => c.authorized).length, 1);
    assert.equal(managed.connections.find(c => c.channel === "hermes").authorized, true);
    assert.deepEqual(writes.at(-1).providers, ["flash"]);
    assert.equal(writes.at(-1).sources.length, 1);
    assert.equal(writes.at(-1).existing, false);
    assert.equal(managed.existing.authorized, 0);
    assert.equal(managed.usage.unknown, 1);
    assert(managed.usage.known_tokens > initial.usage.known_tokens);
    await nav("home");
    await button("route batches", "#wsAutomation ").filter({hasText:"待核对"}).waitFor();
    await shot("b-home");
    await button("route batches", "#wsAutomation ").filter({hasText:"待核对"}).click();
    const batch = loc('[data-batch]').filter({ hasText: "Flash" }).first();
    await batch.waitFor();
    assert.match(await batch.innerText(), /周报的默认语言/);
    assert.match(await batch.innerText(), /180 Token/);
    assert.match(await batch.innerText(), /Hermes/);
    await shot("b-batch");
    const classification = await verifyEffect(batch, "life", /周报的默认语言/);
    await theme("a");
    await shot("a-undo");
    await undoEffect(batch, classification, "life");
    await nav("desk");
    const tab = key => loc('#desk nav [data-value="' + key + '"]');
    await tab("jobs").click();
    await loc(".au-queue").waitFor();
    const reasons = {
      content_guard: "仅本地，未通过外发内容检查", provider_scope: "来源或模型未获授权",
      neighbor_scope: "关联证据不可同时外发", kept_local: "记忆限制为仅本地",
      origin_unverified: "缺少可核实来源",
    };
    const snapshot = await overview();
    const counts = { local_hint: snapshot.managed.reasons.local_hint };
    for (const [key, name] of Object.entries(reasons)) {
      counts[key] = snapshot.events.reasons[key];
      assert(counts[key] > 0, key + JSON.stringify(snapshot.events.reasons));
      const row = loc(".au-reasons > div").filter({ hasText: name });
      assert.equal(await row.locator("strong").innerText(), String(counts[key]));
    }
    assert(counts.local_hint > 0);
    assert((await loc(".au-hints").innerText()).includes("已建立本地候选关联 · " + counts.local_hint + " 批"));
    assert.doesNotMatch(await loc(".au-queue").innerText(), /未注明原因|处理原因未知/);
    if (out) fs.writeFileSync(path.join(out, "reasons.json"), JSON.stringify(counts, null, 2));
    assert(snapshot.managed.reasons.handoff > 0);
    for (const layout of ["a", "b"]) {
      if (layout === "b") await theme(layout);
      const queue = await loc(".au-queue").innerText();
      assert.doesNotMatch(queue, /未注明原因|处理原因未知|已部署|已上线/);
      assert.match(queue, /项目进展 · 本地规则\s+已生成线索\s+.*新修订 · 本地交接线索，待核对/);
      assert.match(queue, /冲突复核 · 本地规则\s+待核对\s+.*证据冲突/);
      assert.match(queue, /语义整理 · Flash · deepseek-v4-1-flash-261017/);
      assert.match(queue, /语义整理 · 本地规则\s+已完成\s+.*已在本地归类/);
      await loc(".au-queue h3").first().scrollIntoViewIfNeeded();
      await shot(layout + "-jobs");
      await loc(".au-queue .dk-entry").filter({hasText:"本地交接线索"}).scrollIntoViewIfNeeded();
      await shot(layout + "-jobs-handoff");
    }
    await theme("a");
    await tab("stats").click();
    await loc("#dkPanel").getByText(/累计用量/).waitFor();
    await shot("a-stats");
    await nav("projects");
    const discovery = loc("#discovery");
    await discovery.locator('[data-discover="enable"]').click();
    await discovery.locator('[data-discover="overview"]').waitFor();
    // The local index runs every 15 seconds. Let Studio refresh the discovery panel.
    const topic = discovery.locator('[data-topic]').filter({hasText:"青枫"}).first();
    await topic.waitFor({timeout: 25000});
    await topic.click();
    const handoff = discovery.locator(".pd-handoff");
    await handoff.waitFor();
    for (const layout of ["a", "b"]) {
      if (layout === "b") await theme(layout);
      const content = await handoff.innerText();
      assert.match(content, /青枫 · 未指定分支[\s\S]*进展待核对[\s\S]*v2[\s\S]*自动学习[\s\S]*试运行位置为乙机/);
      assert.doesNotMatch(content, /已部署|已上线|甲机|丙机|Hermes|备用分支/);
      await handoff.scrollIntoViewIfNeeded();
      await shot(layout + "-handoff-live");
    }
    await theme("a");
    await nav("plans");
    await loc("#settingsPlans").getByText(/全局模式已停用旧版客户端计划/).waitFor();
    assert.equal(await loc("#ac-schedule").count(), 0);
    await nav("home");
    const paused = await hold(true);
    assert(paused.connections.every(c => !c.effective));
    assert.equal(paused.connections.filter(c => c.authorized).length,1);
    assert.equal(paused.usage.known_tokens, managed.usage.known_tokens);
    await hold(false);
    // Consent to the fixed stock alone. Previously checked devices are not needed.
    await openMode();
    await mode("managed");
    await use("flash").check();
    await loc(".au-grant summary").click();
    for (const source of await loc('.au-grant [name="source"]').all()) await source.uncheck();
    assert(await apply.isDisabled());
    await existing.check();
    await loc(".au-buttons .primary:enabled").waitFor();
    assert.match(await apply.innerText(), /允许 Flash 处理 1 条存量记忆/);
    await loc(".au-grant summary").click();
    await shot("a-existing");
    await apply.click();
    await loc("#modal").waitFor({ state: "hidden" });
    const stock = await until(d => d.existing.authorized && d.events.history_done && !d.events.running &&
        !d.events.queued && !d.managed.running && !d.managed.queued);
    assert.equal(stock.existing.authorized, 1);
    assert.equal(stock.usage.known_tokens - managed.usage.known_tokens, 180);
    assert(stock.connections.every(c => !c.authorized));
    assert.equal(writes.at(-1).existing, true);
    assert.deepEqual(writes.at(-1).sources, []);
    await openMode();
    await apply.filter({ hasText: "设置未变化" }).waitFor();
    assert(await existing.isChecked());
    assert(await apply.isDisabled());
    await p.keyboard.press("Escape");
    assert.equal((await hold(true)).existing.authorized, 1);
    assert.equal((await hold(false)).existing.authorized, 1);
    await button("route learning", "#wsAutomation .au-recent ").click();
    await lane("history").click();
    await loc("#lm-all").check();
    await op("undo").click();
    const size = await loc(".lm-review").count();
    assert(size >= 2);
    await shot("a-withdraw");
    // A second session resolves an unrelated candidate while this review is open.
    const before = await overview();
    const other = before.learning.items.find(i => i.status === "pending");
    await request("reject", { version: before.learning.version, ids: [other.id] }, 0, 200, "learning");
    await op("confirm").click();
    await loc("#dkStatus.dk-error").filter({ hasText: "整批均未撤销" }).waitFor();
    assert.equal((await overview()).learning.items.filter(i => i.status === "undone").length, 0);
    await shot("a-withdraw-conflict");
    await loc("#lm-all").check();
    await op("undo").click();
    await op("confirm").click();
    await loc("#dkStatus").filter({ hasText: "撤销完成" }).waitFor();
    const reverted = await overview();
    assert.equal(reverted.learning.items.filter(i => i.status === "undone").length, size);
    await theme("b");
    await shot("b-withdrawn");
    await nav("home");
    await loc("#wsAutomation .au-mode").waitFor();
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("narrow-home");
    await openMode();
    await mode("local");
    await loc(".au-buttons .primary:enabled").waitFor();
    await shot("narrow-mode");
    await p.keyboard.press("Escape");
    for (const k of [1, 2]) {
      const tab = await open(k);
      assert.doesNotMatch(await tab.locator("#wsAutomation").innerText(), /青枫|周报|开发助手/);
      const other = await request("overview", {}, k);
      assert.equal(other.learning.items.length, 0);
      if (k === 1) {
        assert.deepEqual(other.existing, { eligible: 2, authorized: 1 });
        await tab.locator('#wsAutomation .au-mode [data-cmd="route settings"]').click();
        await tab.locator('#agentConsole [data-cmd="automation"]').click();
        await tab.locator(".au-buttons .primary").filter({hasText:"设置未变化"}).waitFor();
        assert(await tab.locator('.au-grant [name="retention"][value="keep"]').isChecked());
        const field = tab.locator('.au-grant [name="retention"][value="all"]');
        assert(await tab.locator(".au-buttons .primary").isDisabled());
        await field.check();
        await tab.locator(".au-buttons .primary:enabled").waitFor();
        assert.match(await tab.locator(".au-buttons").innerText(), /SOTA.*2 条存量记忆/);
        await tab.keyboard.press("Escape");
        assert.equal((await request("overview", {}, k)).existing.authorized, 1);
      }
      await tab.close();
    }
    await request("overview", {}, 3, 403);
    assert.deepEqual(errors, []);
    if (out) fs.writeFileSync(path.join(out, "layout.json"), JSON.stringify(geometry, null, 2));
    console.log(JSON.stringify({ legacy: initial.mode, pending: initial.learning.pending, conflicts: initial.learning.conflicts,
      modes: reverted.history.map(h => h.mode).reverse(), known: managed.usage.known_tokens,
      unknown: managed.usage.unknown, reviewed: 2, existing: stock.existing.authorized, undone: size, captures: geometry.length }));
  } catch (error) {
    if (out) await p.screenshot({path:path.join(out, "failure.png")});
    console.error(errors, await loc("#dkStatus").allTextContents());
    throw error;
  }
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try { await exercise(browser); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
