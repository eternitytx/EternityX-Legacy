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
// Repeated, reversed and obsolete review links must not duplicate peers.
const auto = {
  ...snapshot.edges[0],
  status: "automatic",
  kind: "reviewed_relation",
  relation: "supplement",
};
snapshot.edges.push(
  auto,
  { ...auto, source: key(1), target: key(0) },
  { ...auto, source: key(1), target: key(4), source_revision: 2 },
  { ...auto, source: key(3), target: key(4), status: "accepted" },
);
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
    let snapshots = 0, overviews = 0;
    page.on("request", req => {
      const uri = new URL(req.url()).pathname;
      if (uri === "/studio/caretaker" && req.postDataJSON().op === "graph.snapshot") snapshots++;
      if (uri === "/studio/discovery" && req.postDataJSON().op === "overview") overviews++;
    });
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
      if (uri === "/studio/discovery")
        return route.fulfill({
          json: {
            enabled: true,
            groups: [
              {
                topic: "海星计划",
                active: 3,
                links: [0, 1, 2, 3, 4, 5].map((i) => ({
                  id: key(i),
                  revision: i === 3 ? 4 : 1,
                  state: i === 4 ? "reject" : i === 5 ? "pending" : "auto",
                  branch: "",
                  facet: "项目需求",
                  title: notes[i].title,
                })),
              },
            ],
          },
        });
      if (uri === "/studio/dossier")
        return route.fulfill({ json: { items: [] } });
      return route.fulfill({ json: {} });
    });
    await page.goto("https://studio.invalid/#map");
    const loc = (s) => page.locator(s);
    const shot = async (name) => {
      if (process.env.AGENT_OUT)
        await page.screenshot({
          path: path.join(process.env.AGENT_OUT, name + ".png"),
        });
    };
    const count = loc(".net-count");
    await page.getByText("海星计划", { exact: false }).first().waitFor();
    console.log(await count.innerText());
    assert.equal(await count.innerText(), "313 节点 · 315 连线");
    await shot("constellation");
    await loc("[data-edge-filter=sota]").click();
    assert.match(await count.innerText(), /314 连线/);
    await loc("[data-edge-filter=sota]").click();
    assert(!(await loc(".net-panel").getByText(notes[2].title).count()));
    await loc("[data-edge-filter=guess]").click();
    assert.match(await count.innerText(), /302 连线/);
    await loc("[data-edge-filter=guess]").click();
    await loc(".net-panel [data-pick]").first().click();
    await loc('[data-net="local"]').click();
    assert.equal(await count.innerText(), "4 节点 · 5 连线");
    await shot("project");
    await loc(".net-bar input").fill("海星");
    await loc('[data-net="local"]').click();
    await page.evaluate(() => {
      const solve = placeNetwork;
      window.layoutCount = 0;
      const { arc, clearRect } = CanvasRenderingContext2D.prototype;
      CanvasRenderingContext2D.prototype.clearRect = function(...args) {
        this.canvas.dots = [];
        return clearRect.apply(this, args);
      };
      CanvasRenderingContext2D.prototype.arc = function(...args) {
        this.canvas.dots?.push(args.slice(0, 3));
        return arc.apply(this, args);
      };
      placeNetwork = (...args) => { window.layoutCount++; return solve(...args); };
    });
    await loc("[data-cmd=netPlus]").click();
    const positions = async () => {
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      await page.waitForFunction(() => document.querySelector("canvas#map")?.dots?.length);
      return loc("canvas#map").evaluate(canvas => canvas.dots);
    };
    const before = await positions();
    for (const route of ["list", "home"]) {
      await navigate(page, route);
      await navigate(page, "map");
      await loc("canvas#map").waitFor();
      const after = await positions();
      assert.deepEqual([snapshots, overviews, await page.evaluate(() => window.layoutCount)], [1, 1, 0]);
      assert.equal(await loc(".net-bar input").inputValue(), "海星");
      assert.equal(await count.innerText(), "4 节点 · 5 连线");
      assert.deepEqual(after, before);
    }
    await loc("[data-overview]").click();
    const find = loc(".net-bar input");
    await find.fill(notes[2].title);
    await loc(".net-panel").getByText("暂无匹配节点").waitFor();
    await find.fill("项目记录 1");
    await find.press("Enter");
    await loc("aside h2").filter({ hasText: "项目记录 1" }).waitFor();
    await loc(".branch-peer")
      .filter({ hasText: "相互补充 · SOTA 自动关联" })
      .waitFor();
    assert.equal(await loc(".branch-peer").count(), 1);
    await loc('[data-cmd="backProject"]').click();
    if (
      (await loc('[data-net="linked"]').getAttribute("aria-pressed")) === "true"
    )
      await loc('[data-net="linked"]').click();
    assert.equal(await count.innerText(), "566 节点 · 315 连线");
    await loc('[data-net="linked"]').click();
    await loc("#map").hover();
    await page.mouse.wheel(0, -120);
    await loc("[data-cmd=netFit]").click();
    await loc('[data-layout="tree"]').click();
    await loc(".branch-trail").waitFor();
    await loc('[data-layout="net"]').click();
    await loc("canvas#map").waitFor();
    await navigate(page, "projects");
    await loc("[data-project-network]").click();
    await loc(".net-count").getByText("4 节点 · 5 连线").waitFor();
    await loc("[data-overview]").click();
    for (const width of [1366, 390, 320]) {
      await page.setViewportSize({ width, height: 812 });
      await loc("canvas#map").waitFor();
      await page.evaluate(
        () =>
          new Promise((r) =>
            requestAnimationFrame(() => requestAnimationFrame(r)),
          ),
      );
      assert(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );
      await shot("constellation-" + width);
    }
    const previous = [snapshots, overviews];
    await loc("[data-cmd=reloadData]").click();
    await page.getByText("已更新", { exact: true }).waitFor();
    await page.waitForFunction(() => document.querySelector(".net-msg")?.textContent !== "正在核对关联…");
    assert.deepEqual([snapshots, overviews], previous.map(n => n + 1));
    assert.deepEqual(errors, []);
    console.log("Network and project navigation passed");
  } finally {
    await browser.close();
  }
})();
