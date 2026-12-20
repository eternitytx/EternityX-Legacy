const navigate = require("./navigation.cjs");
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const {AGENT_OUT:out, AGENT_CASE:tag, AGENT_PORT:port, AGENT_OFFLINE:offline}=process.env;
const width = Number(tag.split("-").pop());
const key = fs.readFileSync(0,"utf8");
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",args:["--disable-background-networking"]});
  const page=await browser.newPage({viewport:{width,height:width>600?920:844},deviceScaleFactor:1});
  const errors=[], metrics=[];
  page.on("pageerror",e=>errors.push(e.message));
  page.on("dialog",d=>d.accept());
  page.setDefaultTimeout(5500);
  const act=cmd=>page.locator(`[data-agent="${cmd}"]`).first();
  const choose=title=>page.getByRole("checkbox",{name:title,exact:true});
  const shot=async name=>{
    await page.evaluate(()=>document.fonts.ready);
    await page.evaluate(()=>Promise.all(document.getAnimations().filter(a=>a.effect?.getComputedTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{}))));
    await page.screenshot({path:`${out}/${tag}-${name}.png`});
    const m=await page.evaluate(()=>{
      const get=s=>Array.from(document.querySelectorAll(s)).map(e=>{let r=e.getBoundingClientRect();return [e.dataset.agent||e.className,...["x","y","right","bottom","width","height"].map(k=>Math.round(r[k]*10)/10)]}).filter(r=>r[5]>0);
      const overflow=[...document.querySelectorAll("html,header,#page,#curator,#agentOptions,.ag-compare,.ag-line,.ag-goals,.ag-foot")].filter(e=>e.offsetWidth && e.scrollWidth>e.clientWidth+2).map(e=>e.id||e.className||e.tagName);
      return {controls:get("header > button,.ag-goals button,.ag-head button,.ag-foot button,.ag-source,.ag-source input,.ag-compare section,.ag-apply,.ag-receipt button"),overflow};
    });
    metrics.push({name,...m});
    assert.deepEqual(m.overflow,[],name+" overflow");
  };
  const open=async()=>{
    await navigate(page,"curator");
    await choose("上线计划").first().waitFor();
  };
  try{
    await page.addInitScript(token=>sessionStorage.setItem("recall-session",token),key);
    await page.goto(`http://127.0.0.1:${port}/`);
    await page.locator(".new").waitFor();
    await shot("studio");
    await open();
    assert.equal(await page.locator('[data-goal="question"]').count(),0);
    await page.locator('[data-goal="audit"]').press("Enter");
    assert.match(await page.locator("#agentHint").textContent(),/冲突/);
    await page.locator('[data-goal="relations"]').click();
    assert.match(await page.locator("#agentHint").textContent(),/关联/);
    await choose("工作台设计").check();
    for(const [goal,label] of [["relations","偏好与关系"],["audit","深度复查"]]){
      await page.locator(`[data-goal="${goal}"]`).click();
      await act("local").click();
      await page.locator(".ag-log").waitFor();
      assert.match(await page.locator("#curator h3").innerText(),new RegExp(label));
      await act("home").click();
    }
    await act("clear").click();
    await page.locator('[data-goal="organize"]').click();
    await page.locator('.ag-watch [data-cmd="route maintenance"]').click();
    const watch = page.locator('#settingsMaintenance [data-ac="watch"]');
    await watch.click();
    await page.locator('[data-ac="watch"][aria-checked=true]').waitFor();
    await watch.click();
    await page.locator('[data-ac="watch"][aria-checked=false]').waitFor();
    await open();
    await page.locator('[data-goal="organize"]').click();
    await choose("备份习惯").check();
    await choose("上线计划").first().check();
    await shot("select");
    await act("local").click();
    await act("apply").waitFor();
    await shot("compare");
    await act("apply").click();
    await act("undo").waitFor();
    await act("undo").click();
    await page.getByText("已撤销",{exact:true}).waitFor();
    await act("all").click();
    await act("job").click();
    await page.getByText("已撤销",{exact:true}).waitFor();
    await act("home").click();
    await act("clear").click();
    await page.locator('[data-goal="preferences"]').click();
    await page.locator("#agentQuery").fill("整理规范");
    await choose("档案整理规范").check();
    await act("local").click();
    await act("apply").waitFor();
    await page.locator(".ag-evidence summary").first().click();
    await shot("suggestion");
    await act("apply").click();
    await act("undo").waitFor();
    await page.keyboard.press("Escape");
    await open();
    await act("history").click();
    await act("job").first().click();
    await act("undo").click();
    await page.getByText("已撤销",{exact:true}).waitFor();
    await act("home").click();
    if (offline==="0") {
      await choose("导出功能核验").check();
      await page.locator('[data-goal="progress"]').click();
      await page.locator('[name=agentMode][value=astra]').check();
      await act("preview").click();
      await act("send").waitFor();
      assert.equal(JSON.parse(await page.locator(".ag-payload").textContent()).length,1);
      await shot("preview");
      await act("send").click();
      await page.getByText("导出测试进展",{exact:true}).waitFor();
      await page.locator(".ag-evidence summary").click();
      assert.equal(await page.locator("blockquote").textContent(),"导出测试已通过");
      assert.match(await page.locator(".ag-sharing").innerText(),/只保存私人草稿/);
      await shot("result");
    } else {
      assert.equal(await act("preview").count(),0);
    }
    assert.deepEqual(errors,[]);
    fs.writeFileSync(`${out}/${tag}-measure.json`,JSON.stringify(metrics,null,2));
    console.log(tag,"passed");
  }catch(e){
    await page.screenshot({path:`${out}/${tag}-error.png`});
    console.log(errors,await page.locator("#modal .err").allTextContents());throw e;
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
