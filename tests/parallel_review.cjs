// Called only by parallel.py with disposable credentials for a loopback fixture.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

async function run() {
  const lab = JSON.parse(fs.readFileSync(0, "utf8"));
  assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(lab.url));
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 980 },
        locale: "zh-CN",
        timezoneId: "Asia/Shanghai",
      });
      const errors = [];
      const confirmations = [];
      page.on("pageerror", (e) => errors.push(e.name));
      page.on("dialog", async (d) => {
        confirmations.push(d.message());
        await d.accept();
      });
      page.setDefaultTimeout(8000);
      const button = (name) => page.getByRole("button", { name, exact: true });
      const active = async (id) => {
        const r = await page.request.post(lab.url + "/v1/handoff", {
          headers: { Authorization: "Bearer " + lab.reader },
          data: lab.selector,
          maxRedirects: 0,
        });
        assert.equal(r.status(), 200);
        const result = await r.json();
        assert.equal(result.release, "unknown");
        assert.deepEqual(
          result.items.map((item) => item.id),
          [id],
        );
      };
      const snapshot = async (step) => {
        const overflow = await page
          .locator("#modal")
          .evaluate((el) =>
            Math.max(
              el.scrollWidth - el.clientWidth,
              document.documentElement.scrollWidth - window.innerWidth,
            ),
          );
        assert(
          overflow <= 1,
          "Horizontal overflow in " + step + " at width " + width,
        );
        await page.screenshot({
          path: path.join(lab.out, [step, lab.theme, width].join("-") + ".png"),
        });
      };
      await page.goto(lab.url);
      await page.locator("#signin input").fill(lab.tickets.shift());
      await page.locator("#signin button").click();
      await button("项目档案").click();
      await page.locator("#branches").selectOption(lab.selector.branch);
      await button("证据版本").click();
      const versions = page.locator("#recordHistory .evidence-card");
      await versions.first().waitFor();
      assert.match(await versions.first().innerText(), /甲主机/);
      assert.match(await versions.first().innerText(), /会议一/);
      await button("返回项目档案").click();
      await page.locator('#reviewEntry [data-cmd="reviews"]').click();
      const candidate = page.locator("#comparison");
      await candidate.locator("[data-review=replace]").waitFor();
      const text = await candidate.innerText();
      for (const s of [
        "甲主机",
        "乙主机",
        "会议一",
        "会议二",
        "属性冲突",
        "Hermes",
        "Codex",
      ]) {
        assert(text.includes(s), "Expected comparison field: " + s);
      }
      await active(lab.original);
      await snapshot("review");
      await button("采纳并替换").click();
      await page.locator(".review-recent summary").first().click();
      await active(lab.candidate);
      await page.locator("[data-undo]").first().scrollIntoViewIfNeeded();
      await snapshot("replaced");
      await button("撤销复核").click();
      await candidate.locator("[data-review=replace]").waitFor();
      await active(lab.original);
      assert.equal(await page.locator("[data-undo]").count(), 0);
      assert.equal(confirmations.length, 2);
      assert.match(confirmations[0], /替换/);
      assert.match(confirmations[1], /撤销/);
      assert.deepEqual(errors, []);
      await page.close();
      console.log(
        "Live review, replacement, explicit read and undo OK",
        lab.theme,
        width,
      );
    }
  } finally {
    await browser.close();
  }
}

run().catch((e) => {
  console.error(e.message.replace(/[a-zA-Z0-9_-]{40,}/g, "[redacted]"));
  process.exitCode = 1;
});
