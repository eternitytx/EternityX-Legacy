const navigate = require("./navigation.cjs");
// No network, credentials or external inference. Run with NODE_PATH pointing to Playwright.
const { chromium } = require("playwright"),
  assert = require("node:assert/strict"),
  path = require("node:path"),
  fs = require("node:fs");
const out = process.env.AGENT_OUT;
if (out) fs.mkdirSync(out, { recursive: true });
async function run(browser, theme, mode, width) {
  const web = theme === "b",
    tag = [theme, mode, width].join("-");
  const page = await browser.newPage({
    viewport: { width, height: width < 600 ? 844 : 920 },
    hasTouch: width < 600,
    reducedMotion: "reduce",
  });
  page.setDefaultTimeout(4500);
  const errors = [],
    ops = [],
    metrics = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const dialogs = [];
  let dismiss = false;
  page.on("dialog", (d) => {
    dialogs.push(d.message());
    return dismiss ? d.dismiss() : d.accept();
  });
  const providers = {
    flash: { model: "deepseek/deepseek-flash", host: "flash.example.invalid" },
    astra: { model: "gpt-6.3-astra", host: "astra.example.invalid" },
  };
  const budgets = {
    flash: { calls: 6, call_limit: 40, tokens: 1500, token_limit: 6000, reserved: 500 },
    astra: { calls: 1, call_limit: 10, tokens: 500, token_limit: 2000, reserved: 0 },
  };
  const n = {
    id: "a".repeat(32),
    revision: 3,
    title: "导出功能核验",
    body: "导出测试通过，尚无上线记录。",
    status: "draft",
    client: "Studio",
    owner: "演示",
    scope: "private",
    kind: "event",
    updated: "2026-12-10T11:00:00Z",
    related: [],
  };
  const state = {
    user: n.owner,
    project: "青栎工作室",
    notes: [n, { ...n, title: "他人资料", owner: "其他", id: "b".repeat(32) }],
    prefs: { theme, mode },
    clients: [],
    library: {},
    calls: [],
  };
  const refs = [{ id: n.id, revision: n.revision }];
  const settings = { watch: false, items: [], more: false, providers, budgets };
  const j = {
    id: "e".repeat(32),
    goal: "organize",
    mode: "progressive",
    state: "ready",
    count: 1,
    created: n.updated,
    notes: [n],
    searches: 2,
    changes: [],
    findings: [
      {
        rule: "proposal",
        op: "draft",
        sharing: { suggested: "shared", reason: "适用于团队 <img>" },
        proposal: {
          title: "导出测试进展",
          body: "导出测试通过。",
          kind: "event",
          evidence: [{ source: 1, quote: "导出测试通过" }],
        },
      },
    ],
    route: { outcome: "review", reasons: ["evidence", "invalid"] },
    steps: [
      {
        provider: "flash",
        model: providers.flash.model,
        returned_model: "deepseek-v4-1-flash-261017",
        status: "ok",
        elapsed_ms: 400,
        usage: { input_tokens: 122, output_tokens: 23, total_tokens: 145 },
      },
      {
        provider: "astra",
        model: providers.astra.model,
        returned_model: providers.astra.model,
        status: "invalid",
        elapsed_ms: 1020,
        usage: {},
      },
    ],
  };
  let bad = false,
    obstruct = false,
    stall,
    reading = 0;
  await page.route("**/*", async (r) => {
    const req = r.request(),
      uri = new URL(req.url()).pathname;
    if (["/", "/branches.js", "/settings.js", "/settings.css", "/workspace.js", "/workspace.css", "/app.js", "/agent.js", "/app.css", "/agent.css", "/base.css"].includes(uri))
      return r.fulfill({ path: path.join(__dirname, "../studio", uri === "/" ? "index.html" : uri) });
    const key = web ? uri : uri.replace(/^\/v1/, "");
    const reply = (json, status = 200) => r.fulfill({ json, status });
    if (key === "/login") return reply({ token: "fixture" });
    if (key === "/studio/session") return reply({ session: "fixture" });
    if (key === "/studio/state") return reply(state);
    if (key !== "/studio/agent") return reply({});
    const x = req.postDataJSON();
    ops.push(x);
    if (stall) {
      const resolve = stall;
      stall = null;
      resolve(r);
      return;
    }
    switch (x.op) {
      case "overview":
        return reply({limits:{unlimited:false}});
      case "list":
        return reply(settings);
      case "preview":
        return reply({
          system: "仅按原文核对。",
          text: JSON.stringify([{ title: n.title, body: n.body, source: 1 }]),
          fingerprint: "f".repeat(64),
          providers: (x.mode === "progressive" ? ["flash", "astra"] : [x.mode]).map((key) => ({
            key,
            ...providers[key],
            ...(bad ? { host: "unexpected.invalid" } : {}),
          })),
        });
      case "run":
        if (obstruct) return reply({ detail: "stale" }, 409);
        reading = 0;
        j.mode = x.mode;
        settings.items = [j];
        return reply({ id: j.id });
      case "get":
        if (reading++ === 0) {
          const step = j.steps.find((s) => s.provider === (j.mode === "astra" ? "astra" : "flash"));
          return reply({
            ...j,
            state: "thinking",
            route: null,
            steps: [{ provider: step.provider, model: step.model, status: "running", usage: {} }],
          });
        }
        return reply(j);
      case "cancel":
        return reply({
          ...j,
          state: "cancelled",
          route: null,
          steps: [{ ...j.steps.find((s) => s.provider === j.mode), status: "interrupted" }],
        });
      case "link":
        return reply({ ...j, changes: [{ action: "link", slot: 0, can_undo: true }] });
      case "apply":
        return reply({ ...j, changes: [{ action: "draft", slot: 0, can_undo: true }] });
      case "undo":
        return reply({
          ...j,
          changes: [
            {
              action: j.goal === "relations" ? "link" : "draft",
              slot: 0,
              reverted: true,
              can_undo: false,
            },
          ],
        });
      case "watch":
        settings.watch = x.enabled;
        return reply({ watch: x.enabled });
      default:
        errors.push(x.op);
        return reply({}, 400);
    }
  });
  const loc = (s) => page.locator(s),
    act = (k) => loc('[data-agent="' + k + '"]').first(),
    radio = (k) => loc("[name=agentMode][value=" + k + "]");
  const text = () => loc("#curator").innerText();
  const shot = async (name) => {
    await page.evaluate(() => document.fonts.ready);
    const geo = await page.evaluate(() => {
      const boxes = {};
      for (const el of document.querySelectorAll(
        "#rail .dest-curator,.ag-goals,.ag-goals button,.ag-answer,.ag-sharing,.ag-compare,.ag-console,#page,#curator,.ag-collection,.ag-settings,.ag-modes label,.ag-modes input,.ag-ledger section,.ag-recipients section,.ag-trace li,.ag-quote,.ag-evidence,.ag-foot button,.ag-start,.ag-watch",
      )) {
        if (!el.offsetWidth) continue;
        const { x, y, right, bottom } = el.getBoundingClientRect();
        (boxes[el.className || el.id || el.tagName] ??= []).push([
          x,
          y,
          right,
          bottom,
          el.scrollWidth - el.clientWidth,
        ]);
      }
      return boxes;
    });
    metrics.push({ name, geo });
    for (const [k, v] of Object.entries(geo))
      for (const rect of v) assert(rect[4] < 3, name + " " + k + " overflow " + rect[4]);
    if (out) await page.screenshot({ path: path.join(out, tag + "-" + name + ".png") });
  };
  await page.goto((web ? "https" : "http") + "://studio.invalid/#fixture");
  const open = async () => {
    await navigate(page,"curator");
    await radio("local").waitFor();
  };
  if (theme === "b")
    await page.evaluate(() => {
      window.agentConsole = () => {
        document.querySelector("#page").innerHTML = '<button id="returnAssistant">返回整理</button>';
        document.querySelector("#returnAssistant").onclick = window.openCurator;
      };
    });
  await open();
  if (theme === "b") {
    await loc(".ag-console").click();
    await loc("#returnAssistant").press("Enter");
    await radio("local").waitFor();
  } else assert.equal(await loc(".ag-console").count(), 0);
  assert(await radio("local").isChecked());
  assert.equal(await loc("[data-note]").count(), 1);
  assert(await act("local").isDisabled());
  if (width < 600) await loc("[data-note]").tap();
  else await loc("[data-note]").press("Space");
  await radio("local").press("ArrowRight");
  assert(await radio("flash").isChecked());
  await loc(".ag-budgets h3").waitFor();
  assert.match(await text(), /可用 4,000 Token/);
  assert.match(await text(), /可用 1,500 Token/);
  await loc(".ag-ledger").scrollIntoViewIfNeeded();
  await shot("quota");

  await loc("#page").evaluate((m) => (m.scrollTop = 0));
  await shot("start");
  await act("preview").click();
  await act("send").waitFor();
  assert.equal(await loc(".ag-recipients section").count(), 1);
  assert.match(await text(), /flash.example.invalid/);
  await act("home").click();
  await radio("astra").check();
  bad = true;
  await act("preview").click();
  await loc("#page .ws-content > .err")
    .getByText(/接收方/)
    .waitFor();
  assert.equal(await act("send").count(), 0);
  bad = false;
  await radio("progressive").check();
  await act("preview").click();
  await act("send").waitFor();
  assert.equal(await loc(".ag-recipients section").count(), 2);
  assert.equal(ops.filter((x) => x.op === "run").length, 0);
  assert.deepEqual(
    ops.filter((x) => x.op === "preview").map((x) => x.mode),
    ["flash", "astra", "progressive"],
  );
  assert.deepEqual(JSON.parse(await loc(".ag-payload").textContent()), [
    { title: n.title, body: n.body, source: 1 },
  ]);
  await shot("preview");
  await act("send").press("Enter");
  await act("cancel").waitFor();
  await shot("working");
  const sent = ops.find((x) => x.op === "run");
  assert.match(sent.request_id, /^[a-f0-9]{32}$/);
  assert.deepEqual(sent, {
    op: "run",
    notes: refs,
    mode: "progressive",
    goal: "organize",
    consent: true,
    fingerprint: "f".repeat(64),
    request_id: sent.request_id,
  });
  await act("apply").waitFor();
  assert.match(await text(), /需人工核对/);
  assert.match(await text(), /请求 deepseek\/deepseek-flash · 实际返回 deepseek-v4-1-flash-261017/);
  assert.match(await text(), /输入 122 · 输出 23 · 合计 145 Token/);
  assert.match(await text(), /未返回用量/);
  assert.equal((await text()).match(/gpt-6.3-astra/g).length, 1);
  await loc(".ag-evidence summary").click();
  assert.match(await text(), /可考虑共享/);
  assert.match(await text(), /适用于团队 <img>/);
  assert.equal(await loc(".ag-sharing img").count(), 0);
  assert.equal(await act("apply").innerText(), "存为私人草稿");
  await shot("review");
  await act("apply").click();
  await act("undo").click();
  await page.getByText("已撤销", { exact: true }).waitFor();
  await act("all").click();
  await act("job").waitFor();
  await shot("history");
  j.state = "failed";
  j.error = "budget";
  j.route = null;
  await act("job").click();
  await page.getByText(/云端预算不足/).waitFor();
  await act("home").click();
  await radio("flash").check();
  await act("preview").click();
  obstruct = true;
  await act("send").click();
  await page.getByText(/记录或授权已变化/).waitFor();
  assert.equal(await act("send").count(), 0);
  obstruct = false;
  await act("home").click();
  await radio("astra").check();
  await act("preview").click();
  await act("send").click();
  await act("cancel").waitFor();
  const delayed = new Promise((resolve) => {
    stall = resolve;
  });
  const late = await Promise.race([
    delayed,
    page.waitForTimeout(4500).then(() => {
      throw new Error("poll not received");
    }),
  ]);
  await act("cancel").click();
  await page.getByText(/已停止处理/).waitFor();
  const done = page.waitForEvent("requestfinished", (r) => r === late.request());
  await late.fulfill({ status: 401, json: {} });
  await done;
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.match(await text(), /已中断/);
  for (const selected of ["flash", "astra", "progressive"]) {
    await act("home").click();
    await radio(selected).check();
    j.state = "ready";
    j.mode = selected;
    j.route = { outcome: selected === "progressive" ? "local" : selected, reasons: ["progress"] };
    const savedSteps = j.steps;
    await act("preview").click();
    await act("send").click();
    await act("cancel").waitFor();
    j.steps =
      selected === "progressive"
        ? []
        : [{ ...savedSteps.find((s) => s.provider === selected), status: "ok" }];
    await act("apply").waitFor();
    const latest = ops.filter((x) => x.op === "run").at(-1);
    assert.equal(latest.mode, selected);
    assert.equal(latest.consent, true);
    assert.equal(await loc(".ag-trace li").count(), 1 + j.steps.length);
    if (!j.steps.length) assert.doesNotMatch(await text(), /未返回用量|deepseek|gpt-/);
    j.steps = savedSteps;
  }
  // Keep policy across filtered rows. A policy update after preview cancels authorization.
  const protectedNote = { ...n, id: "c".repeat(32), title: "本机笔记", body: "个人整理笔记" };
  state.notes.push(protectedNote);
  settings.local_only = [protectedNote.id];
  await act("home").click();
  await loc(".ag-private").waitFor();
  await radio("flash").check();
  await page.getByRole("checkbox", { name: "本机笔记，仅本地" }).check();
  await loc("#agentQuery").fill("导出");
  assert.equal(await loc(".ag-private").count(), 0);
  assert(await radio("local").isChecked());
  for (const key of ["flash", "astra", "progressive"]) assert(await radio(key).isDisabled());
  assert.equal(await act("preview").count(), 0);
  assert.match(await text(), /已选内容包含仅本地/);
  await loc("#agentQuery").fill("");
  await shot("restricted");
  await page.getByRole("checkbox", { name: "本机笔记，仅本地" }).uncheck();
  await radio("flash").check();
  await loc('[data-goal="audit"]').click();
  await act("preview").click();
  await act("send").waitFor();
  assert.equal(ops.at(-1).goal, "audit");
  settings.local_only.push(n.id);
  const before = ops.filter((x) => x.op === "run").length;
  await act("send").click();
  await page.getByText(/本地限制已更改/).waitFor();
  assert.equal(ops.filter((x) => x.op === "run").length, before);

  // Workbench deep links must load the requested job with no prior list.
  const showJob = async () => {
    await page.evaluate((id) => window.openCurator(id), j.id);
    await loc(".ag-trace").waitFor();
    assert.deepEqual(ops.at(-1), { op: "get", id: j.id });
  };
  j.goal = "question";
  j.mode = "astra";
  j.steps = [];
  j.route = { outcome: "astra", reasons: [] };
  j.answers = [j.findings[0].proposal];
  await showJob();
  await loc(".ag-answer summary").press("Enter");
  assert.match(await text(), /导出测试通过，尚无上线记录/);
  assert.equal(await loc(".ag-apply,[data-agent=undo]").count(), 0);
  await shot("answer");
  await act("all").click();
  await act("job").waitFor();
  assert.match(await text(), /问记忆/);
  j.answers = [{ ...j.findings[0].proposal, evidence: [{ source: 2, quote: "缺少原文" }] }];
  await showJob();
  assert.equal(await loc(".ag-answer").count(), 0);
  assert.match(await text(), /没有通过原文核验/);
  await act("all").click();
  j.answers = [];
  await act("job").click();
  await page.getByText(/没有通过原文核验的答案/).waitFor();
  assert.equal(await loc(".ag-apply").count(), 0);

  j.goal = "relations";
  const target = { ...n, title: "导出验收安排", status: "active", id: "d".repeat(32) };
  j.findings = [{ rule: "related", op: "inspect", source: 1, target, linkable: false }];
  await showJob();
  assert.equal(await act("link").count(), 0);
  j.findings[0].linkable = true;
  await showJob();
  await shot("link");
  dismiss = true;
  await act("link").click();
  assert.match(dialogs.at(-1), /导出功能核验.*导出验收安排.*双向关联/);
  assert.equal(ops.filter((x) => x.op === "link").length, 0);
  dismiss = false;
  await act("link").press("Enter");
  await page.getByText("已建立双向关联", { exact: true }).waitFor();
  assert.deepEqual(ops.at(-1), { op: "link", id: j.id, slot: 0 });
  assert.equal(await act("link").count(), 0);
  await act("undo").click();
  await page.getByText("已撤销", { exact: true }).waitFor();
  assert.match(dialogs.at(-1), /撤销.*双向关联/);
  assert.deepEqual(ops.at(-1), { op: "undo", id: j.id, slot: 0 });

  j.goal = "audit";
  j.state = "failed";
  for (const [code, hint] of Object.entries({
    mismatch: "版本未",
    auth: "认证失败",
    rate: "已限流",
    timeout: "请求超时",
  })) {
    j.error = code;
    j.steps = [{ provider: "astra", model: providers.astra.model, status: "error", diagnostic: code }];
    j.route = { outcome: "review", reasons: [code] };
    await showJob();
    for (const field of [".ag-trace li small", "#curator .ag-empty"])
      assert((await loc(field).innerText()).includes(hint));
    j.steps = [];
    j.state = "ready";
    await showJob();
    assert((await loc(".ag-trace .ag-review").innerText()).includes(hint));
    j.state = "failed";
  }
  settings.local_only = [];
  budgets.flash.reserved = 4500;
  await act("home").click();
  await radio("flash").waitFor();
  assert(await radio("flash").isDisabled());
  assert(await radio("local").isChecked());
  state.notes = [];
  settings.items = [];
  settings.providers = { flash: null, astra: null };
  await act("history").click();
  await page.getByText(/还没有任务/).waitFor();
  await act("home").click();
  await page.getByText(/暂无私人记忆/).waitFor();
  assert(await radio("progressive").isDisabled());
  await shot("empty");
  await page.setViewportSize({ width: 320, height: 700 });
  // Wait for the resized dialog and backdrop to composite before taking pixels.
  await page.evaluate(
    () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
  );
  await shot("compact");
  await page.setViewportSize({ width, height: width < 600 ? 844 : 920 });
  const malformed = new Promise((resolve) => {
    stall = resolve;
  });
  await act("history").click();
  await (await malformed).fulfill({ json: {} });
  await page.getByText(/暂时无法确认结果/).waitFor();
  assert.equal(await act("send").count(), 0);
  assert.deepEqual(errors, []);
  if (out) fs.writeFileSync(path.join(out, tag + ".json"), JSON.stringify(metrics));
  await page.close();
  console.log(tag, "passed");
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
        await Promise.all([1440, 390].map((w) => run(browser, theme, mode, w)));
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
