// No credentials or service. All requests, including cross-origin, are intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const navigate = require("./navigation.cjs");
const origin = "https://studio.invalid/";
async function check(browser, width) {
  const p = await browser.newPage({ viewport: { width, height: 844 } });
  const user = "演示人";
  const notes = ["课程案例", "交互设计", "课程案例", "其他人的草稿"].map(
    (title, i) => ({
      title,
      body: "合成样本 " + i,
      id: String(i + 1).repeat(32),
      owner: i === 3 ? "其他人" : user,
      scope: "private",
      revision: 1,
      client: "Studio",
      updated: "2026-12-17T08:00:00Z",
      status: i === 0 ? "active" : "draft",
      kind: "decision",
      related: [],
    }),
  );
  const errors = [],
    writes = [];
  p.on("pageerror", (e) => errors.push(e.message));
  p.on("dialog", (d) => d.accept());
  p.setDefaultTimeout(4500);
  await p.route("**/*", (r) => {
    const req = r.request(),
      uri = new URL(req.url()).pathname;
    if (!req.url().startsWith(origin)) return r.abort();
    if (/^\/(?:\w+\.(?:css|js))?$/.test(uri))
      return r.fulfill({
        path: path.join(
          __dirname,
          "../studio",
          uri === "/" ? "index.html" : uri,
        ),
      });
    if (uri === "/studio/session")
      return r.fulfill({ json: { session: "fixture" } });
    if (uri === "/studio/state")
      return r.fulfill({
        json: {
          notes,
          draft_reviews: [
            {id: notes[1].id, revision:1, model:"demo", state:"manual", contextual:true, count:2,
             reason:"请确认仅对平板启用双列布局。<img src=x>"},
            {id: notes[2].id, revision:1, model:"", state:"insufficient", count:1,
             reason:"缺少完整且可校验的用户上下文。"},
          ],
          user,
          project: "样本",
          clients: [],
          calls: [],
          library: {},
          prefs: { theme: "a", mode: "light" },
        },
      });
    if (uri === "/studio/memories") {
      const body = req.postDataJSON(),
        note = notes[1];
      assert.equal(body.id, note.id);
      assert.equal(body.revision, note.revision);
      assert.equal(body.scope, "private");
      if (body.status === "draft")
        assert.equal(body.restore, note.revision - 1);
      writes.push(body.status);
      note.status = body.status;
      note.revision++;
      return r.fulfill({ json: note });
    }
    return r.fulfill({ json: {} });
  });
  await p.goto(origin + "#home");
  const list = p.locator(".ri-list button");
  await p.locator(".ws-inbox button").click();
  await list.first().waitFor();
  assert.equal(await list.count(), 2);
  assert.equal(
    await p.locator("#reviewInbox").getByText("其他人的草稿").count(),
    0,
  );
  assert.match(await p.locator(".ri-why").innerText(), /SOTA 审核.*模型建议复核.*已核对原始上下文/);
  assert.match(await p.locator(".ri-why p").innerText(), /平板启用双列布局/);
  assert.equal(await p.locator(".ri-why img").count(), 0);
  await p.locator("#riLater").click();
  assert.match(await p.locator(".ri-why").innerText(), /本地检查.*依据不足/);
  assert.match(await p.locator(".ri-why p").innerText(), /缺少完整/);
  await p.locator(".ri-match").waitFor();
  assert.equal(await p.locator("#riAccept").count(), 0);
  await list.filter({ hasText: "交互设计" }).click();
  for (const button of ["#riAccept", "#riArchive"]) {
    await p.locator(button).click();
    await p.locator(".ri-status button").click();
    await list.nth(1).waitFor();
    await list.filter({ hasText:"交互设计" }).click();
    assert.equal(await p.locator(".ri-why").count(),0);
  }
  assert.deepEqual(writes, ["active", "draft", "archived", "draft"]);
  assert.equal(
    await p.evaluate(() => document.documentElement.scrollWidth > innerWidth),
    false,
  );
  await navigate(p, "list");
  await p.locator('.memory-views [data-cmd="route map"]').click();
  await p.locator("#map").waitFor();
  await navigate(p, "reviews");
  await list.first().waitFor();
  assert.deepEqual(errors, []);
  await p.close();
}
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    for (const width of [1366, 390, 320]) await check(browser, width);
  } finally {
    await browser.close();
  }
  console.log(
    "Review queue, owner filter, conflict, revision, undo and navigation OK",
  );
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
