// Desktop-only, with all requests intercepted. No server or user data required.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
const navigate = require("./navigation.cjs");

const id = i => i.toString(16).padStart(32, "0");
const origin = "https://studio.invalid/";
const needle = "合成检索短语";
const notes = ["蓝色车票", "装订规则", "电梯检查", "待审记录"].map((title, i) => ({
  title, id: id(i + 1), revision: 1, owner: "用户一", scope: "private",
  related: [], client: "Studio", kind: i === 2 ? "decision" : "fact",
  status: i === 3 ? "draft" : "active",
  body: i ? title + "合成内容" : needle + "正文片段",
  updated: new Date(Date.UTC(2026, 3, 4 + i)).toISOString(),
}));
const state = {
  notes, version: "initial", project: "项目一", user: "用户一",
  clients: [], calls: [], prefs: { theme: "b", mode: "light" },
};
const dir = id(99);
const tree = {
  nodes: [{ id: dir, parent: "", name: "示例子类" }],
  items: [{ id: notes[0].id, revision: 1, node: dir }],
  edges: [],
};

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    const p = await browser.newPage({ viewport: { width: 1536, height: 960 } });
    p.setDefaultTimeout(5000);
    const errors = [];
    let session = "synthetic-session";
    p.on("pageerror", e => errors.push(e.message));
    await p.route("**/*", r => {
      const req = r.request(), uri = new URL(req.url()).pathname;
      if (!req.url().startsWith(origin)) {
        errors.push("external request");
        return r.abort();
      }
      if (/^\/(?:\w+\.(?:css|js))?$/.test(uri))
        return r.fulfill({ path: path.join(__dirname, "../studio", uri === "/" ? "index.html" : uri) });
      if (uri === "/studio/session") return r.fulfill({ json: { session } });
      if (uri === "/studio/search") {
        assert.equal(req.postDataJSON().query, needle);
        return r.fulfill({ json: {items: [notes[0]]} });
      }
      if (uri === "/studio/state") return r.fulfill({ json: state });
      if (uri === "/studio/version") return r.fulfill({ json: { version: state.version } });
      if (uri === "/studio/preferences") {
        state.prefs = req.postDataJSON();
        assert.deepEqual(Object.keys(state.prefs).sort(), ["mode", "theme", "view"]);
        return r.fulfill({ json: state.prefs });
      }
      if (uri === "/studio/caretaker" && req.postDataJSON().op === "graph.snapshot")
        return r.fulfill({ json: tree });
      return r.fulfill({ json: {} });
    });
    const loc = s => p.locator(s);
    const node = s => loc('[data-node="' + s + '"]');
    const selected = async n => assert.equal(await loc("aside h2").innerText(), n?.title || state.project);
    const ready = async () => {
      await loc("#shell").waitFor();
      await p.evaluate(() => lastPrefs);
    };
    const reload = async () => {
      await p.evaluate(() => lastPrefs);
      await p.reload();
      await ready();
    };

    // A first visit starts on the dashboard. A saved route applies when no
    // fragment is present. Explicit routes must survive a conflicting preference.
    await p.goto(origin);
    await loc(".ws-home").waitFor();
    assert.deepEqual(await loc("#rail nav button span").allTextContents(), ["首页","记忆","项目","资料库"]);
    assert.equal(await loc("#rail .ws-user").count(), 1);
    assert.equal(await loc("#shell > header .tabs").count(), 0);
    assert.equal(await loc("body").getAttribute("class"), "b light");
    // Refreshing the state after a search must not dismiss its result dialog.
    await loc("#wsLookup input").fill(needle);
    await loc("#wsLookup input").press("Enter");
    await loc("#found .item").click();
    await selected(notes[0]);
    await p.evaluate(() => lastPrefs);
    for (const [view, route] of ["map", "list", "calls"].entries()) {
      state.prefs.view = view;
      await p.goto(origin + "?open=" + view);
      await ready();
      assert.equal(new URL(p.url()).hash, "#" + route);
    }
    await p.goto(origin + "?deep-link#map");
    await loc('[data-layout="tree"]').click();
    await node("fact").waitFor();
    await loc(".track input").press("ArrowLeft");
    await node("fact").press("Enter");
    await node("fact/dir/" + dir).click();
    await p.getByLabel("筛选分类记忆").fill(needle);
    await loc("#categoryRows .item").click();
    await selected(notes[0]);
    await navigate(p, "account");
    await loc("#settings [name=theme][value=a] + span").click();
    await loc("#settings [type=submit]").click();
    await loc("#settings [role=status]").filter({hasText:"已保存"}).waitFor();
    await loc("#rail .dest-list").click();
    await selected(notes[0]);
    await navigate(p, "list");
    await selected(notes[0]);
    await p.getByLabel("筛选当前列表").fill("电梯");
    await loc(".entry").click();
    await selected(notes[2]);
    await navigate(p, "map");
    await selected(notes[0]);
    assert.equal(await loc(".track input").inputValue(), "1");
    await loc('[data-cmd=returnCategory]').click();
    await loc("aside .asidehd").filter({ hasText: "示例子类" }).waitFor();
    assert.equal(await p.getByLabel("筛选分类记忆").inputValue(), needle);
    await loc("#categoryRows .item").click();
    await navigate(p, "list");
    await selected(notes[2]);
    assert.equal(await p.getByLabel("筛选当前列表").inputValue(), "电梯");
    await loc('[data-cmd=reloadData]').click();
    await p.getByText("已更新", { exact: true }).waitFor();
    await selected(notes[2]);
    assert.equal(await p.getByLabel("筛选当前列表").inputValue(), "电梯");

    // Browser reload restores structured choices. Never retain messages,
    // searches, credentials or form text in the snapshot or URL.
    const checkStorage = async () => {
      const blob = await p.evaluate(() => {
        window.dispatchEvent(new Event("pagehide"));
        return JSON.stringify([location.href, history.state, localStorage, sessionStorage]);
      });
      for (const value of [needle, "电梯", "正文片段", "未提交的内容", session, state.user, state.project])
        assert(!blob.includes(value), "private field persisted");
    };
    await checkStorage();
    await reload();
    await selected(notes[2]);
    assert.equal(await p.getByLabel("筛选当前列表").inputValue(), "");
    await navigate(p, "map");
    await reload();
    await selected(notes[0]);
    assert.equal(await loc(".track input").inputValue(), "1");
    await loc('[data-cmd=returnCategory]').click();
    await loc("aside .asidehd").filter({ hasText: "示例子类" }).waitFor();
    assert.equal(await p.getByLabel("筛选分类记忆").inputValue(), "");
    await navigate(p, "list");
    await loc('[data-cmd="changeFilter draft"]').click();
    await loc(".entry").click();
    await reload();
    await selected(notes[3]);
    assert.equal(await loc(".entry").count(), 1);
    await navigate(p, "home");
    await loc('.ws-welcome [data-cmd="toStatus active"]').click();
    assert.equal(await loc(".entry").count(), 3);
    const first = await loc(".entry").first().elementHandle();
    const search = p.getByLabel("筛选当前列表");
    await search.fill("蓝色");
    assert.equal(await loc(".entry").count(), 1);
    await search.fill("无匹配项");
    assert.equal(await loc(".entry").count(), 0);
    await search.fill("");
    assert.deepEqual(await loc(".entry strong").allTextContents(), notes.slice(0,3).map(n => n.title));
    await loc(".entry").first().click();
    assert.ok(await first.evaluate(el => el.isConnected && el.classList.contains("on")));
    notes[0].revision++;
    await reload();
    await selected(null);

    // Even a shared ID must not restore another session's selection.
    for (const change of [() => session += "-new", () => state.project = "项目二", () => state.user = "用户二"]) {
      await loc(".entry").first().click();
      await selected(notes[0]);
      change();
      await reload();
      await selected(null);
    }
    await loc(".entry").first().click();
    state.notes = notes.slice(1);
    await reload();
    await selected(null);

    // An external version change or a browser history event while editing
    // cannot replace the draft. Follow the request once the editor closes.
    await loc(".new").click();
    await loc("#edit textarea").fill("未提交的内容");
    state.version = "changed";
    await p.evaluate(async () => { await checkUpdates(); location.hash = "map"; });
    await p.waitForFunction(() => location.hash === "#map");
    await checkStorage();
    assert.equal(await loc("#edit textarea").inputValue(), "未提交的内容");
    await loc('#modal [data-cmd="close"]').click();
    await loc("#map").waitFor();
    await p.waitForFunction(() => store.version === "changed");
    assert.deepEqual(errors, []);
    console.log("Desktop memory routes, scoped selections, filters, time, reload and draft protection passed");
  } finally {
    await browser.close();
  }
})().catch(e => {
  console.error(e);
  process.exitCode = 1;
});
