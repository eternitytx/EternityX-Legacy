const navigate = require("./navigation.cjs");
const { chromium } = require("playwright"),
  cp = require("node:child_process"),
  assert = require("node:assert/strict");
const out = process.env.RECALL_EVIDENCE,
  host = "http://127.0.0.1:" + process.env.RECALL_PORT + "/";
if (!out || !process.env.RECALL_HOME)
  throw Error("Use the isolated integration lab only");
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    const p = await browser.newPage({ viewport: { width: 1366, height: 858 } });
    const err = [];
    p.setDefaultTimeout(6200);
    p.on("pageerror", (e) => err.push(e.message));
    const ticket = cp
      .execFileSync(
        ".runtime/bin/python",
        ["-B", "recall.py", "ticket", "--project", "sample"],
        { encoding: "utf8" },
      )
      .trim();
    await p.addInitScript(() => {
      window.copied = "";
      Object.defineProperty(navigator, "clipboard", {
        value: {
          writeText: async (value) => {
            window.copied = value;
          },
        },
      });
    });
    await p.goto(host + "#" + ticket);
    const btn = (name) =>
      p
        .getByRole("button", { name, exact: true })
        .filter({ visible: true })
        .first();
    const check = async (name) => {
      await p.waitForTimeout(180);
      const overflow = await p.evaluate(() =>
        [
          document.documentElement,
          ...document.querySelectorAll(
            "dialog,.libline,.docitem,.library-doc,.refbox",
          ),
        ]
          .filter((n) => n.scrollWidth > n.clientWidth + 2)
          .map((n) => n.className),
      );
      assert.deepEqual(overflow, []);
      await p.screenshot({ path: out + "/library-" + name + ".png" });
    };
    const columns = async () => {
      const layout = p.locator(".liblayout");
      const shown = () => layout.locator(".libpane:visible").count();
      const preview = layout.locator("#libpreview .library-doc");
      const selected = layout.locator(".docitem[aria-pressed=true] strong");
      const current = async () => {
        await preview.waitFor();
        assert.equal(await preview.locator("h3").textContent(), await selected.textContent());
        assert.equal(await p.locator(".libtrail b").textContent(), await selected.textContent());
      };
      assert.equal(await shown(), 3);
      const split = layout.getByRole("separator", { name: "调整主题栏宽度" });
      const width = () => layout.locator("#libtopics").evaluate(n => n.offsetWidth);
      const initial = await width();
      await split.press("ArrowRight");
      assert.equal(await width(), initial + 16);
      await split.dblclick();
      assert.equal(await width(), initial);
      await p.locator(".docitem").last().dblclick();
      await p.locator("dialog[open] .library-doc").waitFor();
      await btn("返回结果").click();
      await current();
      assert.equal(await shown(), 4);
      assert.equal(await p.locator("dialog[open]").count(), 0);
      await check("preview");
      await p.keyboard.press("ArrowDown");
      await p.locator(".pagectrl").filter({hasText:"2 / 2"}).waitFor();
      await current();
      await p.keyboard.press("ArrowUp");
      await p.locator(".pagectrl").filter({hasText:"1 / 2"}).waitFor();
      await current();
      await p.keyboard.press("Space");
      await p.locator("dialog[open] .library-doc").waitFor();
      await btn("返回结果").click();
      await current();
      await p.keyboard.press("Escape");
      assert.equal(await shown(), 3);
      await p.locator('.libtrail [data-level="topic"]').click();
      await p.locator(".pagectrl").filter({hasText:"12 条结果"}).waitFor();
      assert.equal(await p.locator(".libchildren [aria-pressed=true]").getAttribute("data-pick"), "");
      await p.locator('.libchildren [data-pick="首轮审核"]').click();
      await p.locator(".pagectrl").filter({hasText:"10 条结果"}).waitFor();
    };
    for (let [theme, width, height] of [
      ["星图", 1366, 858],
      ["工作台", 390, 844],
      ["星图", 320, 650],
    ]) {
      await p.setViewportSize({ width, height });
      await btn(theme).click();
      if (width === 1366) await p.evaluate(() => { location.hash = "library"; });
      else await navigate(p, "library");
      await p.locator(".docitem").first().waitFor();
      await check("list" + width);
      assert.equal(await p.locator(".docitem").count(), 8);
      await btn("下一页").click();
      await p.waitForFunction(
        () => document.querySelectorAll(".docitem").length === 5,
      );
      const select = (name, value) => p.locator(`#libsearch select[name="${name}"]`).selectOption(value);
      const ready = (text) => p.locator(".pagectrl").filter({hasText:text}).waitFor();
      if (width === 1366) {
        await p.locator('.libtopics [data-pick="质检与复盘"]').click();
        await p.locator('.libchildren [data-pick="首轮审核"]').click();
      } else {
        await select("topic", "质检与复盘");
        await select("subtopic", "首轮审核");
      }
      await ready("10 条结果");
      if (width === 1366) await columns();
      await btn("筛选").click();
      await select("month", "2026-10");
      await select("day", "2026-10-01");
      await ready("10 条结果");
      await check("topic" + width);
      await btn("下一页").click();
      await p.waitForFunction(() => document.querySelectorAll(".docitem").length === 2);
      await p.locator(".docitem").first().click();
      await p.locator(".library-doc .libpath").filter({hasText:"首轮审核"}).waitFor();
      await btn(width === 1366 ? "关闭预览" : "返回结果").click();
      await ready("2 / 2");
      assert.equal(await p.locator('#libsearch select[name="day"]').inputValue(),"2026-10-01");
      await btn("重置筛选").click();
      await ready("13 条结果");
      await p.locator("#libsearch input").fill("不存在的资料");
      await p.locator("#libsearch button[type=submit]").click();
      await p.locator(".libempty").waitFor();
      await btn("密钥引用").click();
      await p.locator(".docitem .has-key").waitFor();
      assert.equal(await p.locator(".docitem").count(), 1);
      await p.locator(".docitem").first().click();
      await btn("复制文件路径").click();
      assert.match(
        await p.evaluate(() => window.copied),
        /\/vault\/[a-f0-9]{32}\.recallkey$/,
      );
      await btn("复制引用").click();
      assert.match(
        await p.evaluate(() => window.copied),
        /^recall-key:\/\/[a-f0-9]{32}$/,
      );
      await p.locator(".refhelp summary").click();
      assert.equal(await p.locator(".library-doc img").count(), 0);
      await check("detail" + width);
      await btn(width === 1366 ? "关闭预览" : "返回结果").click();
      await p.locator(".docitem .has-key").waitFor();
      await p.keyboard.press("Escape");
    }
    assert.deepEqual(err, []);
    console.log(
      "Library, sealed references, filtering, source metadata, escaping and file path copy OK on desktop and mobile",
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e.message);
  process.exitCode = 1;
});
