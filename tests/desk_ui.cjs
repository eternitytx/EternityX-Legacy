const navigate = require("./navigation.cjs");
// Synthetic Studio. All asset and API requests stay inside the browser fixture.
const { chromium } = require("playwright"),
  assert = require("node:assert/strict"),
  path = require("node:path"),
  fs = require("node:fs");
const out = process.env.AGENT_OUT;
if (out) fs.mkdirSync(out, { recursive: true });
async function test(browser, theme, mode, width) {
  const mobile = width <= 780,
    web = theme === "b",
    tag = [theme, mode, width].join("-");
  const page = await browser.newPage({
    viewport: { width, height: mobile ? 844 : 940 },
    hasTouch: mobile,
    reducedMotion: "reduce",
  });
  page.setDefaultTimeout(3500);
  const errors = [],
    calls = [],
    metrics = [],
    prompts = [];
  let cancel = false,
    hold,
    legacy = false,
    expired = false;
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("dialog", (d) => {
    prompts.push(d.message());
    return cancel ? d.dismiss() : d.accept();
  });
  const now = "2026-12-16T03:42:15Z";
  const notes = [
    "归档保留 30 天",
    "归档保留 60 天",
    "导出前先检查原文",
    "每周工作摘要",
    "测试记录",
    "接口规范",
  ].map((title, i) => ({
    id: String(i + 1).repeat(32),
    owner: "林川",
    scope: "private",
    kind: "experience",
    status: "active",
    updated: now,
    revision: i + 1,
    title,
    body: title + "。私人原文 <script>，仅供核对。",
    client: "Studio",
    related: [],
    record: {
      topic: "青栎",
      branch: "feature/export",
      stage: i ? "tested" : "decided",
      evidence: "记录 " + (i + 1),
      certainty: "reported",
    },
  }));
  const state = {
    notes,
    project: "青栎工作室",
    user: "林川",
    clients: [],
    calls: [],
    prefs: { theme, mode },
    library: { document: 2 },
  };
  const [a, b, c] = notes,
    providers = {
      flash: { host: "flash.invalid", model: "Flash" },
      astra: { host: "astra.invalid", model: "Astra" },
    };
  const info = {
    release: "1.0",
    usage: { astra: { missing: 2 } },
    health: {
      flash: {
        configured: true,
        last: now,
        status: "ok",
        model: "deepseek-v4-1-flash-261017",
        diagnostic: null,
      },
      astra: { configured: true, last: now, status: "error", model: null, diagnostic: "timeout" },
    },
    worker: { running: true, pending: 3 },
    automation: { enabled: true, cloud: false },
    providers,
    clients: [{ id: "e".repeat(32), client: "同步客户端", access: "write", enabled: false }],
    goals: [{ id: "g1", text: "复核导出记录的保存期限", state: "open" }],
    events: [
      { time: now, kind: "目录整理", detail: "核对 6 条记忆，更新 2 个目录。" },
      { time: now, kind: "冲突复核", detail: "两条记录的保留期限不同，等待确认。" },
    ],
  };
  const tree = {
    batch: "batch",
    nodes: [
      { id: "root", name: "产品工作", parent: "", count: 3, locked: false },
      { id: "sub", name: "导出与归档", parent: "root", count: 2, locked: false },
    ],
    items: notes.slice(0, 3).map((n) => ({
      id: n.id,
      node: "sub",
      revision: n.revision,
      summary: n.title,
      atoms: ["先核对原文", "再更新目录"],
    })),
  };
  const evolution = {
    items: notes.map((n, i) => ({
      id: n.id,
      revision: n.revision,
      layer: "L" + (i % 5),
      state: "active",
      protected: i === 0,
      reason: "项目记录",
    })),
    edges: notes.slice(1).map((n, i) => ({
      id: "edge" + i,
      source: a.id,
      target: n.id,
      kind: i ? "related" : "conflict",
      status: i ? "explicit" : "inferred",
      evidence: "保留期限存在差异",
      discovered: now,
    })),
    history: [],
    conflicts: [{ id: "edge0", left: a.id, right: b.id, reason: "同一对象的保留期限不一致" }],
  };
  const card = {
    id: c.id,
    revision: c.revision,
    title: "导出操作建议",
    body: "导出前，先核对原文。",
    fingerprint: "f".repeat(64),
  };
  const trial = {
    id: "t",
    state: "ready",
    baseline: 1,
    semantic_weight: 1.1,
    train: 12,
    holdout: 8,
    before: 0.65,
    after: 0.81,
    regressions: 0,
    created: now,
  };
  const learn = {
    policy: { semantic_weight: 1 },
    trials: [],
    quality: { samples: 40, hits: 3, ms: 12 },
    candidates: [card],
    grants: [],
    shares: [{ author: "另一位作者", mine: false, title: "通用建议", body: "核对范围。", created: now }],
    history: [],
  };
  const answer = {
    answer: "请核对保存期限。 [1]",
    needs_review: true,
    steps: ["本地检索"],
    sources: [{ ...a, excerpt: "保留 30 天" }],
  };
  const limits = { unlimited: true, task_tokens: 24000, rounds: 2 },
    budgets = {},
    usage = {};
  for (const k of Object.keys(providers)) {
    limits[k] = { calls: 12, tokens: 8000, input_rate: 1, output_rate: 2 };
    budgets[k] = { calls: 14, tokens: 9100, call_limit: 12, token_limit: 8000, reserved: 50 };
    usage[k] = {
      by_day: { "2026-12-16": 50 },
      calls: 14,
      ok: 14,
      errors: 0,
      inputs: 31,
      outputs: 19,
      missing: 0,
      estimated_usd: 0.01,
    };
  }
  const agent = {
    worker: info.worker,
    providers,
    limits,
    budgets,
    usage,
    local_only: [],
    plans: [],
    previous: "0".repeat(64),
  };
  await page.addInitScript(() => sessionStorage.setItem("recall-session", "fixture"));
  await page.route("**/*", async (route) => {
    const req = route.request(),
      uri = new URL(req.url()).pathname;
    if (/^\/(?:index\.html|[a-z]+\.(?:css|js))?$/.test(uri))
      return route.fulfill({ path: path.join(__dirname, "../studio", uri === "/" ? "index.html" : uri) });
    const key = web ? uri : uri.replace(/^\/v1/, "");
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (key === "/studio/session") return reply({ session: "fixture" });
    if (key === "/studio/state") return reply(state);
    if (key === "/login") {
      errors.push("desk hash used as ticket");
      return reply({}, 403);
    }
    if (req.method() !== "POST") return reply({});
    const x = req.postDataJSON();
    calls.push({ key, x });
    if (key === "/studio/agent") {
      if (x.op === "settings") agent.limits = x.limits;
      if (x.op === "list") return reply({ items: [], watch: false, local_only: [], budgets, providers });
      return reply(agent);
    }
    if (key === (web ? "/studio/ask" : "/v1/ask".slice(3))) return reply(answer);
    if (key !== "/studio/caretaker") return reply({});
    if (uri !== (web ? "" : "/v1") + "/studio/caretaker") errors.push(uri);
    if (legacy) return route.fulfill({ status: 404, json: {} });
    if (hold) {
      const resolve = hold;
      hold = null;
      resolve(route);
      return;
    }
    switch (x.op) {
      case "overview":
        return reply(info);
      case "goal.add":
        info.goals.unshift({ id: "g2", text: x.text, state: "open" });
        break;
      case "goal.finish":
        info.goals.find((g) => g.id === x.id).state = "done";
        break;
      case "run":
        break;
      case "automation":
        info.automation = { enabled: x.enabled, cloud: x.cloud };
        break;
      case "client.grant":
        info.clients[0].enabled = x.enabled;
        break;
      case "atlas.tree":
        return reply(tree);
      case "atlas.preview":
        return reply({ ...tree, fingerprint: "preview" });
      case "atlas.apply":
        if (expired) return reply({ detail: "过期" }, 409);
        break;
      case "atlas.rename":
        tree.nodes[1].name = x.name;
        break;
      case "atlas.lock":
        tree.nodes[1].locked = x.locked;
        break;
      case "atlas.undo":
        if (x.preview) return reply(tree);
        tree.batch = null;
        break;
      case "evolution.overview":
        return reply(evolution);
      case "evolution.scan":
        break;
      case "evolution.impact":
        return reply({ impacts: [{ id: b.id, via: a.id, depth: 1, needs_review: true }] });
      case "evolution.layer":
        evolution.items.find((n) => n.id === x.id).layer = x.layer;
        break;
      case "evolution.resolve":
        evolution.conflicts = [];
        evolution.history = [
          { id: "event", op: "resolve", peer: x.winner, note: b.id, can_undo: true, at: now },
        ];
        break;
      case "evolution.undo":
        evolution.history[0].can_undo = false;
        break;
      case "adaptation.overview":
        return reply(learn);
      case "adaptation.evaluate":
        if (x.confirm) {
          trial.state = "active";
          learn.policy = { semantic_weight: 1.1, trial: trial.id };
        } else learn.trials = [trial];
        break;
      case "adaptation.rollback":
        trial.state = "rolled_back";
        learn.policy = { semantic_weight: 1 };
        break;
      case "adaptation.grant":
        learn.grants = [
          { id: "grant", note: c.id, revision: c.revision, state: "pending", updated: now },
        ];
        break;
      case "adaptation.share":
        learn.shares.push({ ...card, id: "copy", mine: true, author: state.user, created: now });
        learn.grants[0].state = "published";
        break;
      case "adaptation.withdraw":
      case "adaptation.revoke":
        learn.shares.length = 1;
        learn.grants[0].state = "withdrawn";
        break;
      case "consult":
        if (x.query === "部分超时")
          return reply({
            ...answer,
            steps: [
              "flash · ok · 214 ms",
              "astra · timeout · 65000 ms",
              "云端未提供可核验结论，保留本地结果。",
            ],
          });
        if (x.query === "等待超时") return reply({}, 504);
        return reply({
          ...answer,
          steps:
            x.query === "只查本地"
              ? ["本次仅在本地检索。"]
              : x.query === "未知路径"
                ? []
                : ["flash · ok · 190 ms", "已复核原句和来源版本。"],
        });
      case "usage.report":
        return reply({
          rows: [
            {
              day: "2026-12-16",
              provider: "flash",
              model: "deepseek-v4-1-flash-261017",
              project: state.project,
              goal: "question",
              calls: 3,
              inputs: 410,
              outputs: 65,
              missing: 1,
              ms: 204,
              ok: 3,
              cost: 0.001,
            },
          ],
        });
      default:
        errors.push(x.op);
        return reply({}, 422);
    }
    return reply({ ok: true });
  });
  const loc = (s) => page.locator(s),
    d = (k) => loc('#desk [data-d="' + k + '"]').first(),
    f = (k) => loc('[data-form="' + k + '"]');
  const last = (op) => calls.filter((c) => c.x.op === op).at(-1)?.x;
  async function wait() {
    await loc("#dkPanel > *").first().waitFor();
    await page.waitForFunction(() => !document.querySelector("#desk")?.inert);
  }
  async function click(k) {
    await d(k).click();
    await wait();
  }
  async function submit(k) {
    await f(k).locator("button:not([type=button])").first().click();
    await wait();
  }
  async function nav(k) {
    if (k === "atlas" || k === "events") {
      await navigate(page, k === "atlas" ? "atlas" : "desk");
      if (k === "events") await loc('#dkPanel [data-value="events"]').click();
      await wait();
      return;
    }
    const group = {home:"desk", jobs:"desk", stats:"desk", graph:"atlas", life:"atlas", share:"conflicts", policy:"conflicts", access:"conflicts"}[k] || k;
    if (!(await loc('#desk nav [data-value="' + k + '"]').count())) await navigate(page,group);
    await loc('#desk nav [data-value="' + k + '"]').click();
    await wait();
  }
  async function shot(name) {
    await page.evaluate(
      () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
    );
    const boxes = await page.evaluate(() => {
      const all = {};
      for (const el of document.querySelectorAll(
        "header,.heading,.dk-body,.dk-head,.dk-content,#dkPanel,.dk-form,.dk-columns,.dk-map,.dk-tree,.dk-layers,.dk-leaves button,#modal,.ac-meta,.ac-usage,.dk-nav,.dk-nav button,.dk-facts>*",
      )) {
        if (!el.clientWidth) continue;
        const { x, y, width, height } = el.getBoundingClientRect();
        (all[el.className || el.id || el.tagName] ??= []).push([
          x,
          y,
          width,
          height,
          el.scrollWidth - el.clientWidth,
        ]);
      }
      return all;
    });
    if (out) await page.screenshot({ path: path.join(out, tag + "-" + name + ".png") });
    metrics.push({ name, boxes });
    for (const [key, v] of Object.entries(boxes))
      for (const rect of v) assert(rect[4] <= 2, name + " " + key + " overflow " + rect[4]);
  }
  try {
    await page.goto((web ? "https" : "http") + "://studio.invalid/#desk");
    await wait();
    await shot("home");
    assert.deepEqual(await loc("#desk nav [data-value]").evaluateAll(
      nodes => nodes.map(n => n.dataset.value)), ["home", "learning", "jobs", "stats"]);
    for (const key of ["reviews","conflicts","batches","calls","curator"]) {
      assert(await loc(`#dkPanel [data-cmd="route ${key}"]`).isVisible(), key);
    }
    const runtime = loc(".dk-runtime summary");
    assert.equal(await loc(".dk-diagnostics").isVisible(), false);
    await runtime.click();
    const home = await loc("#dkPanel").innerText();
    for (const word of [
      "1.0",
      "任务服务运行中",
      "本地自动巡检",
      "deepseek-v4-1-flash-261017",
      "等待模型响应超时",
      "近 7 天有 2 次用量待确认",
    ])
      assert(home.includes(word), word);
    info.worker.running = false;
    state.notes = [];
    const health = info.health;
    delete info.health;
    await click("refresh");
    await page.getByText("从第一条记忆开始").waitFor();
    await runtime.click();
    assert.equal(await page.getByText("暂无调用状态", { exact: true }).count(), 2);
    await page.getByText("待服务启动").waitFor();
    await shot("empty");
    info.automation.enabled = false;
    info.health = {
      flash: { configured: false, status: null },
      astra: { configured: true, status: "interrupted", last: now },
    };
    await click("refresh");
    await runtime.click();
    await page.getByText("未配置", { exact: true }).waitFor();
    await page.getByText(/上次调用中断/).waitFor();
    await page.getByText("已关闭", { exact: true }).waitFor();
    info.automation.enabled = true;
    await d("create").click();
    await loc("#edit").waitFor();
    assert(await loc("#edit [name=scope][value=private]").isChecked());
    await page.keyboard.press("Escape");
    state.notes = notes;
    info.worker.running = true;
    info.health = health;
    await navigate(page, "desk");
    await wait();
    await click("refresh");
    assert.equal(last("consult"), undefined);
    if (mobile) {
      await loc("#openMenu").press("Enter");
      assert(await loc("#rail [aria-current]").evaluate((el) => el === document.activeElement));
      await page.keyboard.press("Escape");
      assert(await loc("#openMenu").evaluate((el) => el === document.activeElement));
    }
    await f("goal").locator("input").fill("核对目录");
    await f("goal").locator("input").press("Enter");
    await wait();
    await page.getByText("核对目录", { exact: true }).waitFor();
    await click("finish");
    assert.equal(last("goal.finish").id, "g2");
    const query = "核对 <script> 归档规则";
    await page.evaluate(query => window.recallDesk("chat", {query}), query);
    await wait();
    assert.equal(await loc("textarea[name=query]").inputValue(), query);
    assert.equal(await loc("#dkPanel script").count(), 0);
    assert.equal(last("consult"), undefined);
    assert(!calls.some(c => c.key.endsWith("/ask")));
    assert(!page.url().includes(encodeURIComponent(query)));
    await nav("atlas");
    assert.equal(await loc(".memory-views button").count(), 3);
    await loc("[data-d=directory][data-value=sub]").click();
    await shot("atlas");
    await f("rename").locator("input").fill("新目录");
    await submit("rename");
    assert.deepEqual(last("atlas.rename"), { op: "atlas.rename", id: "sub", name: "新目录" });
    await click("lock");
    assert.equal(last("atlas.lock").locked, true);
    await click("preview");
    expired = true;
    await click("apply");
    assert.equal(await d("apply").count(), 0);
    await click("refresh");
    expired = false;
    await click("preview");
    await click("apply");
    assert.equal(last("atlas.apply").fingerprint, "preview");
    await click("undoAtlas");
    await click("confirmUndo");
    assert.deepEqual(last("atlas.undo"), { op: "atlas.undo", batch: "batch" });
    await nav("graph");
    await shot("graph");
    await click("impact");
    await page.getByText(/含推断/).waitFor();
    await click("focus");
    evolution.items[1].revision++;
    await nav("conflicts");
    assert.equal(await d("resolve").count(), 0);
    evolution.items[1].revision--;
    await click("refresh");
    await shot("conflict");
    await click("resolve");
    assert.deepEqual(last("evolution.resolve"), { op: "evolution.resolve", id: "edge0", winner: a.id });
    await nav("life");
    await loc("#desk .dk-box summary").filter({hasText:"演化历史与撤销"}).click();
    await click("undoEvolution");
    assert.equal(last("evolution.undo").id, "event");
    await loc("[data-form=layer] select").first().selectOption("L2");
    await submit("layer");
    assert.deepEqual(last("evolution.layer"), {
      op: "evolution.layer",
      id: b.id,
      revision: 2,
      layer: "L2",
    });
    await click("scan");
    await shot("life");
    await nav("jobs");
    await click("run");
    await shot("jobs");
    await nav("access");
    await f("automation").locator("[name=cloud]").check();
    await submit("automation");
    assert.deepEqual(last("automation"), { op: "automation", enabled: true, cloud: true });
    await loc("#dkClientAccess > summary").click();
    await click("grantClient");
    assert.equal(last("client.grant").enabled, true);
    await shot("access");
    await click("grantClient");
    await nav("chat");
    const q = f("ask").locator("textarea");
    await q.fill("核对归档时间");
    await loc("[name=depth]").selectOption("fast");
    assert(await loc("[name=cloud]").isDisabled());
    await submit("ask");
    await loc(".dk-talk article").first().waitFor();
    assert.equal(last("consult"), undefined);
    await q.fill("再次核对归档时间");
    await loc("[name=depth]").selectOption("deep");
    await loc("[name=cloud]").check();
    await submit("ask");
    await loc(".dk-talk article").nth(1).waitFor();
    assert.deepEqual(last("consult"), { op: "consult", query: "再次核对归档时间", depth: "deep" });
    await shot("chat");
    await loc(".dk-talk article")
      .nth(1)
      .getByText(/已发云/)
      .waitFor();
    await loc(".dk-talk article")
      .first()
      .getByText(/待核对 · 原文有省略/)
      .click();
    await page.getByText("查看同版本原文").first().click();
    await loc(".dk-talk article").first().getByText(a.body, { exact: true }).waitFor();
    for (const [query, label] of [
      ["只查本地", "仅本地 · 未发云"],
      ["未知路径", "是否发云未确认"],
      ["部分超时", "已发云 · 部分请求超时 · 保留本地结果"],
      ["等待超时", "咨询等待超时"],
    ]) {
      await q.fill(query);
      await loc("[name=cloud]").check();
      await submit("ask");
      await loc(query === "等待超时" ? "#dkStatus" : ".dk-talk article:last-child")
        .getByText(new RegExp(label))
        .waitFor();
    }
    assert.equal(calls.filter((c) => c.x.op === "consult").length, 5);
    await nav("policy");
    await click("evaluate");
    await shot("policy");
    await click("activate");
    assert.deepEqual(last("adaptation.evaluate"), { op: "adaptation.evaluate", id: "t", confirm: true });
    await click("rollback");
    await nav("share");
    await shot("share");
    cancel = true;
    await click("grant");
    assert.equal(last("adaptation.grant"), undefined);
    cancel = false;
    await click("grant");
    assert.deepEqual(last("adaptation.grant"), {
      op: "adaptation.grant",
      id: c.id,
      revision: 3,
      fingerprint: card.fingerprint,
      confirm: true,
    });
    assert(prompts.at(-1).includes(card.body) && !prompts.at(-1).includes(c.body));
    await click("publish");
    assert.deepEqual(last("adaptation.share"), { op: "adaptation.share", id: "grant" });
    assert.equal(await loc("[data-d=withdraw]").count(), 1);
    await click("withdraw");
    assert.equal(last("adaptation.withdraw").id, "copy");
    await click("grant");
    await click("revoke");
    await nav("events");
    await loc("[name=event]").selectOption("目录整理");
    await shot("events");
    await nav("stats");
    await shot("stats");
    await page.getByText(/不代表零消耗/).waitFor();
    await page.getByText(/暂不估价/).waitFor();
    await d("console").click();
    await loc("[name=unlimited]").waitFor();
    assert(await loc("[name=unlimited]").isChecked());
    await loc("[name=unlimited]").uncheck();
    await loc("#ac-limits [type=submit]").click();
    await loc(".ac-error .ac-ok").waitFor();
    assert.equal(last("settings").limits.unlimited, false);
    assert.equal(last("settings").limits.flash.calls, 12);
    await shot("budget");
    await loc("[data-ac=desk]").click();
    await wait();
    await page.keyboard.press("Escape");
    await loc("#desk").waitFor({ state: "hidden" });
    await shot("studio");
    await navigate(page, "desk");
    await wait();
    const delayed = new Promise((resolve) => (hold = resolve));
    await d("refresh").click();
    const late = await delayed;
    await nav("graph");
    const finished = page.waitForEvent("requestfinished", (r) => r === late.request());
    await late.fulfill({ status: 401, json: {} });
    await finished;
    await loc(".dk-map").waitFor();
    legacy = true;
    await nav("home");
    await page.getByText("当前服务暂不支持此功能。").waitFor();
    await nav("chat");
    assert(await loc("[name=cloud]").isDisabled());
    await q.fill("本地问题");
    await loc("[name=depth]").selectOption("auto");
    await submit("ask");
    await loc(".dk-talk article").first().waitFor();
    assert.equal(await loc("#desk script").count(), 0);
    assert.deepEqual(errors, []);
    if (out) fs.writeFileSync(path.join(out, tag + ".json"), JSON.stringify(metrics));
    console.log(tag, "passed");
  } catch (e) {
    console.error(tag, errors, await loc("#dkStatus").allTextContents(), calls.at(-1)?.x);
    if (out) await page.screenshot({ path: path.join(out, tag + "-error.png") });
    throw e;
  } finally {
    await page.close();
  }
}
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    for (const theme of ["a", "b"])
      for (const mode of ["dark", "light"])
        await Promise.all([1440, 390].map((w) => test(browser, theme, mode, w)));
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
