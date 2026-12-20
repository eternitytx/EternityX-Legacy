const navigate = require("./navigation.cjs");
// Isolated contract fixture. All network requests are intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function exercise(browser, theme, width) {
  const page = await browser.newPage({
    timezoneId: "Asia/Shanghai",
    viewport: { width, height: 890 },
  });
  page.setDefaultTimeout(3000);
  const errors = [],
    writes = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const sample = (id, topic, stage, certainty) => ({
    id: String(id).repeat(32),
    title: "记录" + id,
    body: "<img>正文",
    client: "Hermes",
    owner: "owner",
    revision: 1,
    kind: "event",
    scope: "private",
    status: "active",
    related: [],
    updated: "2026-12-0" + id + "T11:00:00Z",
    record: {
      topic,
      stage,
      certainty,
      branch: "feature/check",
      evidence: "<img> run-" + id,
    },
  });
  const notes = [
    sample(3, "青枫", "tested", "confirmed"),
    sample(2, "青枫", "decided", "reported"),
    sample(1, "青杉", "released", "reported"),
  ];
  notes[0].revision = 4;
  const released = sample(4, "青枫", "released", "confirmed");
  released.record.branch = "main";
  const blank = sample(5, "青枫", "unknown", "reported");
  blank.record.branch = "";
  notes.push(released, blank);
  const evidence = notes.slice(0,2).map(n => ({
    note: n.id, revision:n.revision, occurred: Date.parse(n.updated)/1000, stage:n.record.stage,
    record:true, quote:n.body, source:"studio",
  }));
  const progress = {topic:"青枫",branch:"feature/check",task:"progress",needs_review:true,evidence};
  const linked = {...blank, id:"6".repeat(32), title:"关联校样", record:null};
  const excluded = {...linked,id:"7".repeat(32),owner:"other",scope:"shared"};
  const inferred = {...progress, task:"audit",branch:"", evidence:[
    {...evidence[0],note:linked.id,revision:1,record:false,stage:"released",quote:""},
  ]};
  const group = {
    topic:"青枫", active:1, links:[{...linked,branch:"",state:"auto",facet:"进展"}],
    brief_disabled:theme==="b",
    brief:theme==="b" ? undefined : {state:"off",provider:"",items:[{id:blank.id,revision:1,summary:"不可恢复的旧摘要"}]},
    handoffs:[progress, inferred, {...inferred,evidence:[{...inferred.evidence[0],note:excluded.id}]},
      {...progress,branch:"main"}, {...progress,topic:"青杉"},
      {...progress,task:"audit",evidence:[evidence[0],{...evidence[1],revision:99}]}],
  };
  let receive;
  let reads = 0;
  const state = {
    user: "owner",
    project: "演示",
    notes: width===1440 ? [...notes,linked,excluded] : notes,
    library: { document: 12 },
    clients: [],
    calls: [],
    prefs: { theme },
  };
  const https = theme === "b";
  await page.route("**/*", (route) => {
    const req = route.request(),
      uri = new URL(req.url()).pathname;
    if (["/", "/branches.js", "/settings.js", "/settings.css", "/workspace.js", "/workspace.css", "/app.js", "/app.css", "/base.css"].includes(uri))
      return route.fulfill({
        path: path.join(
          __dirname,
          "../studio",
          uri === "/" ? "index.html" : uri,
        ),
      });
    const key = https ? uri : uri.replace(/^\/v1/, "");
    if (key === "/login") return route.fulfill({ json: { token: "fixture" } });
    if (key === "/studio/session")
      return route.fulfill({ json: { session: "fixture" } });
    if (key === "/studio/state") return route.fulfill({ json: state });
    if (key === "/studio/discovery") {
      if (req.postDataJSON().op !== "overview") writes.push(req.postDataJSON());
      return route.fulfill({json:{enabled:true,groups:[group],providers:["flash"],version:"fixture"}});
    }
    if (key === "/studio/history/" + notes[0].id)
      return route.fulfill({json:[{...notes[0],actor:"合成来源"}]});
    if (key === "/studio/dossier") {
      reads++;
      return route.fulfill({ json: { version: 1, items: notes } });
    }
    if (key === "/studio/timeline") {
      receive(route);
      return;
    }
    if (key === (https ? "/studio/memories" : "/memories")) {
      writes.push(req.postDataJSON());
      return route.fulfill({ json: notes[0] });
    }
    return route.fulfill({ json: {} });
  });
  const btn = (name) => page.getByRole("button", { name, exact: true });
  await page.clock.setFixedTime(new Date("2026-12-15T10:00:00Z"));
  await page.goto((https ? "https" : "http") + "://studio.invalid/#fixture");
  await navigate(page, "projects");
  await page.waitForSelector("#topics");
  if(width===1440){
    const panel=page.locator("#discovery");
    await panel.locator("[data-topic]").first().click();
    const changes=panel.locator(".pd-handoff");
    assert.equal(await changes.locator(".pd-change").count(),2);
    assert.equal(await changes.locator(".pd-evidence").count(),3);
    assert.match(await changes.innerText(),/feature\/check[\s\S]*已测试[\s\S]*已决定/);
    assert.equal(await changes.locator("img").count(),0);
    assert.match(await changes.innerText(),/未指定分支[\s\S]*差异待核对[\s\S]*未提供可核对片段/);
    assert.match(await changes.innerText(),/上线线索，待核对/);
    assert.doesNotMatch(await changes.innerText(),/已部署|已上线/);
    assert.match(await panel.innerText(),/本项目已停用云端摘要/);
    assert.doesNotMatch(await panel.innerText(),/不可恢复的旧摘要|关闭并清除摘要/);
    if(process.env.AGENT_OUT)await page.screenshot({path:path.join(process.env.AGENT_OUT,theme+"-handoff.png")});
    await changes.locator("button").first().click();
    await page.locator("#modal .version").waitFor();
    await page.keyboard.press("Escape");
    await panel.getByText("配置云端整理").click();
    let asked=false;
    page.once("dialog",d=>{asked=d.message().includes("Flash");return d.dismiss()});
    await panel.locator("[data-discover=brief_on]").click();
    assert(asked);
    assert.equal(writes.length,0);
    await panel.locator("[data-discover=collapse]").click();
  }
  const text = () => page.locator("#milestones").innerText();
  assert.match(await text(), /上线状态未知/);
  assert.match(await text(), /已测试 · 本人确认/);
  assert.match(await text(), /feature\/check/);
  assert.match(await text(), /Hermes/);
  assert.deepEqual(await page.locator(".milestone h3").allTextContents(), [
    "记录3",
    "记录2",
  ]);
  assert.equal(await page.locator("#milestones img").count(), 0);
  const branch = page.getByLabel("分支", { exact: true });
  await branch.selectOption("main");
  assert.match(await text(), /最近上线记录 · 已上线 · 本人确认/);
  await branch.selectOption("");
  assert.match(await text(), /上线状态未知/);
  const time = page.locator("#asOf");
  const replay = async (day, expectedBranch = "feature/check") => {
    await time.fill("2026-12-0" + day + "T16:05:09");
    const sent = page.waitForRequest("**/studio/timeline");
    const intercepted = new Promise((resolve) => {
      receive = resolve;
    });
    if (day === 7) await time.press("Enter");
    else await btn("回看记录").click();
    const req = await sent;
    assert.equal(req.method(), "POST");
    assert.equal(
      new URL(req.url()).pathname,
      (https ? "" : "/v1") + "/studio/timeline",
    );
    assert.deepEqual(req.postDataJSON(), {
      topic: "青枫",
      branch: expectedBranch,
      as_of: "2026-12-0" + day + "T08:05:09.000Z",
    });
    const route = await intercepted;
    return async (items, status = 200) => {
      const done = page.waitForEvent("requestfinished", (r) => r === req);
      await route.fulfill({
        status,
        json: {
          version: 1,
          as_of: req.postDataJSON().as_of.replace(".000Z", "+00:00"),
          items,
        },
      });
      await done;
      await page.evaluate(() => new Promise(requestAnimationFrame));
    };
  };
  const old = sample(3, "青枫", "implemented", "reported");
  old.title = "当时的标题";
  old.body = "当时的正文";
  old.record.evidence = "<img> 实现说明";
  await time.fill("2026-12-16T08:00");
  await btn("回看记录").click();
  assert.equal(await time.evaluate((el) => el.validity.customError), true);
  const lateBlank = await replay(6, "");
  await branch.selectOption("feature/check");
  await lateBlank([blank]);
  assert.match(await text(), /当前记录/);
  const slow = await replay(5);
  const latest = await replay(7);
  await latest([old, released, { ...old, status: "archived" }]);
  await page.getByText("当时的标题").waitFor();
  await slow([], 401);
  assert.match(await text(), /只读回看/);
  assert.match(await text(), /16:05:09/);
  assert.match(await text(), /已开发 · 自述/);
  assert.match(await text(), /当时的正文/);
  assert.match(await text(), /<img> 实现说明/);
  assert.match(await text(), /v1/);
  assert.match(await text(), /上线状态未知/);
  assert.equal(await page.locator(".milestone").count(), 1);
  assert.equal(await page.locator("#milestones :is(button,img)").count(), 0);
  assert.equal(await btn("新增记录").count(), 0);
  assert(
    await page
      .locator("#page")
      .evaluate((el) => el.scrollWidth <= el.clientWidth),
  );
  const obsolete = await replay(8);
  await time.fill("2026-12-04T01:02:03");
  await obsolete([old]);
  assert.match(await text(), /时间已更改/);
  await (
    await replay(4)
  )([]);
  assert.match(await text(), /没有可回看的记录/);
  await (
    await replay(6)
  )([], 404);
  assert.match(await text(), /暂不支持/);
  assert.equal(await page.locator(".milestone").count(), 0);
  const late = await replay(9);
  await btn("回到当前").click();
  await page.locator("#branches").waitFor();
  await late([old]);
  assert.equal(reads, 2);
  assert.match(await text(), /v4/);
  assert.doesNotMatch(await text(), /当时的标题/);
  assert.equal(writes.length, 0);
  await page.selectOption("#topics", "青杉");
  assert.match(await text(), /已上线 · 自述/);
  assert.equal(await page.locator(".milestone").count(), 1);
  await btn("新增记录").click();
  assert.equal(await page.inputValue("[name=topic]"), "青杉");
  assert(await page.isDisabled("[name=scope][value=shared]"));
  await page.fill("[name=title]", "新增测试");
  await page.fill("[name=body]", "合成材料");
  await page.selectOption("[name=stage]", "tested");
  await btn("保存并生效").click();
  assert.equal(writes.length, 0);
  await page.fill("[name=evidence]", "run-42");
  await page.check("[name=confirmed]");
  await btn("保存并生效").click();
  await page.waitForSelector("#modal", { state: "hidden" });
  assert.deepEqual(writes[0].record, {
    topic: "青杉",
    stage: "tested",
    branch: "",
    certainty: "confirmed",
    evidence: "run-42",
  });
  if (width === 390) await page.locator("aside [data-cmd=dismiss]").click();
  await navigate(page, "projects");
  await btn("打开记忆").first().click();
  await btn("编辑").click();
  assert.equal(await page.inputValue("[name=topic]"), "青枫");
  assert.equal(await page.inputValue("[name=evidence]"), "<img> run-3");
  assert.equal(await page.isChecked("[name=confirmed]"), false);
  assert(
    await page
      .locator("#modal")
      .evaluate((el) => el.scrollWidth <= el.clientWidth),
  );
  assert.deepEqual(errors, []);
  await page.close();
}

(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    for (const theme of ["a", "b"])
      for (const width of [1440, 390]) await exercise(browser, theme, width);
  } finally {
    await browser.close();
  }
  console.log("Studio dossier desktop and mobile contract checks passed");
})();
