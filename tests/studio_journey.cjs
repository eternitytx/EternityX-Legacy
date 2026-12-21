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
  let groups=[{topic:"Recall",active:3,links}];
  if (auto) links[1].state="pending";
  const global = auto==="global" || auto==="partial";
  if (global) {
    const partial=auto==="partial";
    const project=registered.auto_projects[0];
    notes[1].kind="entity";
    project.refs[1].role="背景";
    project.refs[1].preview={title:notes[1].title,body:"获准历史摘要"};
    notes[1].body="不得展示原始正文";
    Object.assign(registered.auto_status,{origin:"global",state:partial?"budget":"done",
      scanned:120,eligible:86,analyzed:partial?30:86,excluded:34});
    Object.assign(project,{name:"记忆中控台",previous_name:"整理与检索",branch:"beta"});
    project.refs.forEach((r,i)=>r.branch=i===3?"mobile":"beta");
    // An unrelated local topic cannot nominate or rename a project. A
    // rejection, conflicting link or branch mismatch must still win.
    if (partial) {
      groups=[{topic:"旧线索",active:0,links:[{...links[6],branch:"beta"},links[3]]}];
      project.refs[3].branch="beta";
      for (const [id,title,scope] of [["9","已冲突","private"],["a","共享记忆","shared"]]) {
        const n={...notes[0],id:id.repeat(32),title,scope};
        notes.push(n);
        project.refs.push({id:n.id,revision:2,role:"背景",branch:"beta"});
        if (scope==="private") groups[0].links.push({id:n.id,revision:2,branch:"beta",conflict:true,state:"pending"});
      }
    } else {
      groups=undefined;
      project.refs.splice(6,1);
    }
    registered.auto_projects.push({name:"仅一条依据",branch:"beta",refs:[project.refs[0],project.refs[0],project.refs[4]]});
  }
  const family=auto==="family" || auto==="virtual";
  if (family) {
    const virtual=auto==="virtual";
    notes[2].record={topic:"自动整理",branch:"",certainty:"confirmed",evidence:"模拟验收",stage:"released"};
    const refs=registered.auto_projects[0].refs;
    groups=[];
    const project=(identity,name,ids,branch="")=>({identity,name,branch,refs:ids.map(i=>refs[i])});
    registered.auto_projects=[
      project("a",virtual?"接入与同步":"Recall",[0,1]),
      project("b","自动整理",[1,2]),
      project("c","独立项目",[0,1]),
      project("d","移动分支",[0,1],"mobile")
    ];
    const edge=(identity,i,revision=2)=>({identity,evidence:[{id:refs[i].id,revision}]});
    registered.auto_families=[{name:"Recall",branch:"",parent:virtual?"":"a",
      children:[...(virtual?[edge("a",0)]:[]),edge("b",2),edge("c",0,1),edge("d",0)]}];
  }
  await p.route("**/*",r=>{
    const req=r.request(),uri=new URL(req.url()).pathname;
    const json=data=>r.fulfill({json:data});
    if (!req.url().startsWith(origin)) return r.abort();
    if (/^\/(?:\w+\.(?:css|js))?$/.test(uri)) return r.fulfill({path:path.join(__dirname,"../studio",uri==="/"?"index.html":uri)});
    if (uri==="/studio/session") return json({session:"fixture"});
    if (uri==="/studio/state") return json({notes,user,project:"样本",draft_reviews:checks,clients:[],calls:[],library:{},prefs:{theme:"a",mode:"light"}});
    if (uri==="/studio/discovery") return json({...registered,enabled:true,groups,providers:[],version:"demo"});
    if (uri==="/studio/caretaker" && req.postDataJSON().op==="graph.snapshot") return json({nodes:[],items:[],edges:[]});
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
  assert.equal(await p.locator("#wsProjectCount").innerText(),family?"3":"1");
  if (family) {
    const count=auto==="virtual"?2:1;
    assert.match(await lead.innerText(),new RegExp(count+" 个子项目 · 3 条依据"));
    await lead.getByText("查看项目演化").click();
    const area=p.locator(".pj-evolution");
    await area.getByText("合并时间线").waitFor();
    assert.equal(await area.locator("li").count(),3);
    assert.doesNotMatch(await area.locator(".pj-summary").innerText(),/已上线/);
    assert.equal(await area.locator("nav [data-journey]").count(),3);
    assert.equal(await area.locator(".pj-children button").count(),count);
    assert.match(await area.locator(".pj-origin").nth(1).innerText(),/、自动整理/);
    assert(await area.evaluate(e=>e.scrollWidth<=e.clientWidth+2));
    if (process.env.AGENT_OUT) await p.screenshot({path:process.env.AGENT_OUT+"/tree-"+width+".png",fullPage:true});
    if (width>850) {
      await area.locator("[data-expand]").click();
      await area.locator(".pj-branches").getByText("自动整理").click();
    } else await area.locator(".pj-children").getByText("自动整理").click();
    assert.equal(await area.locator("li").count(),2);
    assert.match(await area.locator(".pj-summary").innerText(),/最近确认 · 已上线/);
    assert.doesNotMatch(await area.locator("ol").innerText(),/来源展示与优先级/);
    await area.locator(".pj-evidence summary").click();
    assert.match(await area.locator(".pj-evidence").innerText(),/每日整理的产出 · v2/);
    await area.locator(".pj-back").click();
    assert.equal(await area.locator("li").count(),3);
    if (width>850) {
      await area.locator("[data-project-network]").click();
      const graph=p.locator(".net-panel");
      await graph.locator("h2").getByText("Recall").waitFor();
      assert.match(await graph.innerText(),/Astra 推断 · 子项目/);
      assert.equal(await graph.locator("[data-pick]").count(),3);
    }
    assert.deepEqual(errors,[]);
    return p.close();
  }
  if (auto) {
    assert.match(await lead.innerText(),/Astra 自动建档 · 3 条依据/);
    const coverage=auto==="partial"?/本轮预算不足.*上次完成 2026-12-18.*扫描 120 条.*可分析 86 条.*已分析 30 条.*未送出 34 条/s:
      /Astra 全库建档 · 已完成.*扫描 120 条.*可分析 86 条.*已分析 86 条.*未送出 34 条/s;
    if (global) {
      assert.doesNotMatch(await p.locator("#wsProjects").innerText(),/不可见来源/);
      assert.match(await p.locator("#wsProjects .pj-status").innerText(),coverage);
      assert.match(await lead.innerText(),/记忆中控台 \/ beta/);
      if (process.env.AGENT_OUT) await p.locator("#wsProjects").screenshot({path:process.env.AGENT_OUT+"/home-"+auto+".png"});
    }
    await lead.getByText("查看项目演化").click();
    const timeline=p.locator(".pj-evolution");
    await timeline.getByText("项目演化",{exact:true}).waitFor();
    assert.equal(await timeline.locator("li").count(),3);
    if (global) {
      assert.match(await timeline.innerText(),/获准历史摘要/);
      assert.doesNotMatch(await timeline.innerText(),/不得展示原始正文/);
    }
    assert.match(await timeline.innerText(),auto==="partial" ? /上次更新 · 决策/ : /本轮更新 · 决策/);
    assert.doesNotMatch(await timeline.innerText(),/生成演化|待核对|已排除|移动端筛选/);
    assert.equal(await p.locator("#addRecord").isVisible(),false);
    if (process.env.AGENT_OUT) await p.screenshot({path:process.env.AGENT_OUT+"/auto-"+auto+".png"});
    if (global) {
      assert.match(await timeline.innerText(),coverage);
      assert.match(await timeline.innerText(),/原名「整理与检索」/);
      assert.match(await timeline.innerText(),/背景/);
      assert.doesNotMatch(await timeline.innerText(),/仅一条依据|已冲突|共享记忆|错误版本|不可见来源|尚未确认|本人确认/);
      assert(await timeline.evaluate(e=>e.scrollWidth<=e.clientWidth+2));
      assert.equal(await p.locator(".pj-sources").evaluate(e=>e.open),false);
      if (width>850) {
        await timeline.locator("[data-project-network]").click();
        const graph=p.locator(".net-panel");
        await graph.locator("h2").getByText("记忆中控台 / beta").waitFor();
        assert.equal(await graph.locator("[data-pick]").count(),3);
        assert.match(await graph.innerText(),/Astra · 决策/);
      }
    }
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
  try {
    await check(b,1366,"family");
    await check(b,390,"virtual");
    await check(b,1366,true);
    await check(b,1366,"global");
    await check(b,390,"partial");
    for (const width of [1366,390,320]) await check(b,width);
  }
  finally { await b.close(); }
  console.log("Project history, global register, graph, coverage, scope, branches and review undo passed");
})();
