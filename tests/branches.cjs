// Synthetic desktop workspace. The same split as a large migrated space.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
const navigate = require("./navigation.cjs");
const key = (i) => i.toString(16).padStart(32, "0");
const notes = Array.from({ length: 533 }, (_, i) => ({
  id: key(i),
  revision: 1,
  kind: i < 312 ? "preference" : i < 494 ? "entity" : "experience",
  status: "active",
  owner: "示例",
  scope: "private",
  related: [],
  title: "项目记录 " + (i + 1),
  body: "独立验收内容",
  client: "Studio",
  updated: new Date(Date.UTC(2026, 11, 16 - Math.floor(i / 2))).toISOString(),
}));
const topics = [
  "项目交接",
  "开发工具",
  "界面设计",
  "系统部署",
  "知识管理",
  "模型设置",
  "资料归档",
  "安全规范",
  "反馈处理",
  "图片索引",
  "数据备份",
  "服务维护",
  "手动确认",
  "存储",
  "设备",
  "日常沟通",
];
const snapshot = {
  nodes: topics.flatMap((name, i) => [
    { id: "g" + i, parent: "", name },
    { id: "l" + i, parent: "g" + i, name: "分组 " + (i + 1) },
  ]),
  items: notes.flatMap((n, i) =>
    i < 207 || (i >= 312 && i < 368) || (i >= 494 && i < 511)
      ? [
          {
            id: n.id,
            revision: 1,
            redacted: i === 2,
            node: "l" + (i % topics.length),
          },
        ]
      : [],
  ),
  edges: Array.from({ length: 15 }, (_, i) => ({
    source: key(i),
    target: key(i + 1),
    source_revision: 1,
    target_revision: 1,
    kind: "same_topic",
    status: "inferred",
  })),
};
notes[2].title = "不应在图中展示";
notes[3].title = '<img src=x onerror="throw 1">';
notes[16].related = [key(17)];
const state = {
  notes,
  dimensions: 512,
  project: "演示空间",
  user: "示例",
  clients: [],
  calls: [],
  prefs: { theme: "b", mode: "dark" },
};
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  });
  try {
    const page = await browser.newPage({
      viewport: { width: 1660, height: 960 },
    });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.setDefaultTimeout(4400);
    await page.route("**/*", (route) => {
      const req = route.request(),
        uri = new URL(req.url()).pathname;
      if (/^\/(?:\w+\.(?:css|js))?$/.test(uri))
        return route.fulfill({
          path: path.join(
            __dirname,
            "../studio",
            uri === "/" ? "index.html" : uri,
          ),
        });
      if (uri === "/studio/state") return route.fulfill({ json: state });
      if (uri === "/studio/session")
        return route.fulfill({ json: { session: "fixture" } });
      if (
        uri === "/studio/caretaker" &&
        req.postDataJSON().op === "graph.snapshot"
      )
        return route.fulfill({ json: snapshot });
      return route.fulfill({ json: {} });
    });
    const loc = (s) => page.locator(s);
    const node = (s) => loc('[data-node="' + s + '"]');
    const shot = async (name) => {
      await page.waitForTimeout(80);
      assert.deepEqual(
        await page.evaluate(() => {
          const boxes = Array.from(
            document.querySelectorAll("#map .target"),
            (n) => n.getBoundingClientRect(),
          );
          return boxes.flatMap((a, i) =>
            boxes
              .slice(i + 1)
              .filter(
                (b) =>
                  a.left < b.right &&
                  b.left < a.right &&
                  a.top < b.bottom &&
                  b.top < a.bottom,
              )
              .map(() => i),
          );
        }),
        [],
      );
      if (process.env.AGENT_OUT)
        await page.screenshot({
          path: path.join(process.env.AGENT_OUT, name + ".png"),
        });
    };
    await page.goto("https://studio.invalid/#map");
    await loc('[data-layout="tree"]').click();
    await page.getByText("实线表示分类归属").waitFor();
    const stats = await page.evaluate(
      ({ notes, snapshot }) => {
        const t = memoryTree(notes, snapshot, kinds, "demo");
        for (const n of t.nodes.values())
          if (
            !n.note &&
            n.cards.length !==
              n.children.reduce((a, c) => a + c.cards.length, 0)
          )
            throw Error("non-partition");
        const empty = {
          ...snapshot,
          items: snapshot.items.map((n) => ({ ...n, revision: 0 })),
          edges: snapshot.edges.map((e) => ({ ...e, target_revision: 2 })),
        };
        const stale = memoryTree(notes.slice(0, 3), empty, kinds, "demo");
        const web = { ...notes[2], title: "服务文档", body: "https://example.invalid/help" };
        const shown = memoryTree([web], snapshot, kinds, "demo").leaves.get(web.id);
        if (shown.name !== web.title) throw Error("web note title was hidden");
        const subset = memoryTree(notes.slice(0, 1), snapshot, kinds, "demo");
        return [
          t.leaves.size,
          t.root.children.map((n) => n.cards.length),
          t.nodes.get("preference/dates").cards.length,
          t.leaves.get(notes[2].id).name.includes(notes[2].title),
          stale.peers.size,
          stale.nodes.has("preference/dir/g0"),
          subset.peers.size,
        ];
      },
      { notes, snapshot },
    );
    assert.deepEqual(stats, [533, [312, 182, 39], 105, false, 0, false, 0]);
    await shot("overview");
    await node("preference").click();
    assert.equal(await loc("#categoryRows button").count(), 312);
    await shot("preference");
    await page.getByLabel("下一组", { exact: true }).click();
    await page.getByLabel("上一组", { exact: true }).click();
    await node("preference/dir/g0").press("Enter");
    assert.equal(await loc("#categoryRows button").count(), 13);
    await node("preference/dir/l0").click();
    await shot("records");
    await node("note/" + key(0)).click();
    await loc('[data-edge="inferred"]').first().waitFor({ state: "attached" });
    assert.equal(await loc(".branch-peer").count(), 1);
    assert.equal(await node("note/" + key(2)).getAttribute("data-level"), "2");
    await shot("link");
    await node("note/" + key(1)).click();
    assert.equal(await loc(".branch-peer").count(), 2);
    await node("note/" + key(0)).click();
    await page.getByLabel("返回分类", { exact: true }).click();
    await node("note/" + key(16)).click();
    await loc('[data-edge="explicit"]').waitFor({ state: "attached" });
    await page.locator(".branch-trail button").first().click();
    await node("preference").click();
    await node("preference/dates").click();
    assert.equal(await loc("#categoryRows button").count(), 105);
    await shot("months");
    await page.getByLabel("筛选分类记忆").fill("项目记录 209");
    assert.equal(await loc("#categoryRows button").count(), 1);
    await loc("#categoryRows button").click();
    await page.getByText("暂无关联 · 显示同组记忆").waitFor();
    await page.getByRole("button", { name: "星图", exact: true }).click();
    await shot("unlinked");
    await navigate(page, "home");
    await navigate(page, "map");
    await page.getByText("实线表示分类归属").waitFor();
    await loc(".track input").press("Home");
    assert.equal(await node("preference").count(), 0);
    assert.deepEqual(errors, []);
    console.log(
      "533 notes, 280 filed, 253 by date, branch coverage, page turns, links, revision gates, timeline and navigation passed",
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
