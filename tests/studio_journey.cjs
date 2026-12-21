// Synthetic sources only. Verify version filtering, branch separation, ordering and undo.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const navigate = require("./navigation.cjs");
const origin = "https://studio.invalid/";
async function check(browser, width, auto=false) {
  const p = await browser.newPage({viewport:{width,height:850}});
  p.setDefaultTimeout(5000);
  const user="测试账户";
  const notes=["来源展示与优先级","蓝图校准","每日整理的产出","移动端筛选","不可见来源","错误版本","已排除","尚未确认"].map((title,i)=>({
    title, id:String(i+1).repeat(32),revision:2,owner:i===4 ? "其他" : user,scope:"private",
    status:i===7?"draft":"active",kind:"decision",client:"Codex",related:[],updated:"2026-12-18T04:15:00Z",
    body:["管理面板标明来源设备和客户端，优先完善自动召回。","项目以蓝图为开发基准，持续校准功能。","每日整理将分析结果转为项目档案，保留每次变化的依据。"][i]||"样例"
  }));
  const errors=[];
  p.on("pageerror",e=>errors.push(e.message));
  p.on("dialog",d=>d.accept());
  const checks=notes.slice(0,3).map((n,i)=>({id:n.id,revision:2,state:"approved",count:4,at:"2026-12-1"+(5+i)+"T02:00:00Z"}));
  const links=notes.map((n,i)=>({id:n.id,revision:i===5?1:2,title:n.title,branch:i===3?"mobile":"",
    state:i===6?"reject":i===7?"pending":"auto",facet:"项目需求",reason:"已核对来源工作目录与项目主题"}));
  const registered = auto ? {
    auto_status:{day:"2026-12-18",hour:3,state:"done"},
    auto_projects:[{name:"Recall",branch:"",refs:links.map((l,i)=>({
      id:l.id,revision:l.revision,role:i===2?"决策":"需求",changed:i===2
    }))}]
  } : {};
  if (auto) links[1].state="pending";
  await p.route("**/*",r=>{
    const req=r.request(),uri=new URL(req.url()).pathname;
    const json=data=>r.fulfill({json:data});
    if (!req.url().startsWith(origin)) return r.abort();
    if (/^\/(?:\w+\.(?:css|js))?$/.test(uri)) return r.fulfill({path:path.join(__dirname,"../studio",uri==="/"?"index.html":uri)});
    if (uri==="/studio/session") return json({session:"fixture"});
    if (uri==="/studio/state") return json({notes,user,project:"样本",draft_reviews:checks,clients:[],calls:[],library:{},prefs:{theme:"a",mode:"light"}});
    if (uri==="/studio/discovery") return json({...registered,enabled:true,groups:[{topic:"Recall",active:3,links}],providers:[],version:"demo"});
    if (uri==="/studio/dossier") return json({items:[]});
    if (uri==="/studio/memories") {
      const b=req.postDataJSON();
      assert.equal(b.restore,1); assert.equal(b.status,"draft");
      const n=notes.find(n=>n.id===b.id);
      n.revision++; n.status="draft";
      return json(n);
    }
    return json({});
  });
  await p.goto(origin+"#home");
  const lead=p.locator(".ws-lead");
  await lead.waitFor();
  assert.equal(await p.locator("#wsProjectCount").innerText(),"1");
  if (auto) {
    assert.match(await lead.innerText(),/Astra 自动建档 · 3 条依据/);
    await lead.getByText("查看项目演化").click();
    const timeline=p.locator(".pj-evolution");
    await timeline.getByText("项目演化",{exact:true}).waitFor();
    assert.equal(await timeline.locator("li").count(),3);
    assert.match(await timeline.innerText(),/本轮更新 · 决策/);
    assert.doesNotMatch(await timeline.innerText(),/生成演化|待核对|已排除|移动端筛选/);
    assert.equal(await p.locator("#addRecord").isVisible(),false);
    if (process.env.AGENT_OUT) await p.screenshot({path:process.env.AGENT_OUT+"/auto.png"});
    assert.deepEqual(errors,[]);
    return p.close();
  }
  assert.match(await lead.innerText(),/建议建档 · 3 条依据/);
  await lead.locator("[data-build]").click();
  const builder=p.locator("#evolutionBuilder");
  assert.doesNotMatch(await builder.locator(".evo-rows").innerText(),/不可见来源|错误版本|已排除|尚未确认|移动端筛选/);
  await builder.locator("input").nth(1).uncheck();
  await builder.locator("button").click();
  const editor=p.locator("#edit");
  assert.equal(await editor.locator("[name=stage]").inputValue(),"unknown");
  assert.equal(await editor.locator("[name=topic]").inputValue(),"Recall");
  assert.equal(await editor.locator("[name=related]:checked").count(),2);
  assert.equal(await editor.locator("[name=scope][value=shared]").isDisabled(),true);
  assert.doesNotMatch(await editor.locator("textarea").inputValue(),/蓝图校准/);
  await p.keyboard.press("Escape");
  await navigate(p,"projects");
  const area=p.locator(".pj-evolution");
  await area.locator("ol li").first().waitFor();
  assert.equal(await area.locator("li").count(),3);
  assert.doesNotMatch(await area.innerText(),/不可见来源|错误版本|已排除|尚未确认|移动端筛选/);
  assert.match(await area.locator("li").first().innerText(),/每日整理的产出/);
  assert(await area.evaluate(e=>e.scrollWidth<=e.clientWidth+2));
  if (process.env.AGENT_OUT) await p.screenshot({path:process.env.AGENT_OUT+"/journey-"+width+".png"});
  await area.locator("[data-order]").click();
  assert.match(await area.locator("li").first().innerText(),/来源展示/);
  if (width>850) await area.locator("[data-journey='1']").click();
  else await area.locator("select").selectOption("1");
  assert.equal(await area.locator("li").count(),1);
  assert.match(await area.locator("li").innerText(),/移动端筛选/);
  await navigate(p,"reviews");
  await p.locator("[data-undo]").click();
  await p.locator(".ri-list").getByText("来源展示与优先级").waitFor();
  await navigate(p,"projects");
  await area.locator("li").first().waitFor();
  assert.equal(await area.locator("li").count(),2);
  assert.deepEqual(errors,[]);
  await p.close();
}
(async()=>{
  const b=await chromium.launch({executablePath:process.env.CHROME_PATH||"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",args:["--disable-background-networking"]});
  try { await check(b,1366,true); for (const width of [1366,390,320]) await check(b,width); }
  finally { await b.close(); }
  console.log("Project history, branches, scope, chronology and automatic review undo passed");
})();
