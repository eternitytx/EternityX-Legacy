// Synthetic Studio overview and discovery responses, no outbound requests.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const navigate = require("./navigation.cjs");
const out = process.env.AGENT_OUT;
const uid = i => String(i).repeat(32);
const note = (i,title,body) => ({ id:uid(i), revision:2, title, body, owner:"演示人", scope:"private",
  status:"active", kind:"event", updated:"2026-11-08T08:00:00Z", client:"工具甲", related:[] });
const notes = [
  note(1,"青枫测试","青枫的桌面端已完成回归测试。"), note(2,"测试环境","缺少旧版测试包。"),
  note(3,"发布前检查","补齐旧版测试包后再验证。"), {...note(4,"青枫","桌面应用"),kind:"entity"},
  {...note(5,"乙机","验收设备"),kind:"entity"}, {...note(6,"禁止展示","禁止展示"),owner:"其他人"},
];
notes.push({...note(7,"验收测试","精确分支的测试已完成。"),record:{topic:"青枫",branch:"fix/A",stage:"tested",certainty:"confirmed",evidence:"回归记录"}});
notes.push({...note(8,"试运行决定","青枫在丙机试运行。计划在丙机部署预览版。丙机已部署测试工具。"),kind:"decision"});
notes.push({...note(9,"检索服务","检索服务部署在青枫。"),kind:"entity"});
notes.push(note("a","服务配置","检索服务部署在青枫。"),note("b","设备配置","青枫部署在乙机。"));
const support = i => ({id:uid(i),revision:2,updated:notes[0].updated});
const proposal = {...notes[2],branch:"",facet:"部署准备",state:"pending",reason:"两条来源互相佐证",
  support:support("a"),anchors:[support("a"),support("b")]};
const pilot={subject:"青枫",note:uid(8),revision:2,branch:"",occurred:1794124800,kind:"pilot",evidence:"青枫在丙机试运行。"};
const site={id:"a".repeat(64),name:"丙机",kind:"device",links:[pilot,
  {...pilot,kind:"planned_on",evidence:"计划在丙机部署预览版。"},
  {...pilot,subject:"测试工具",kind:"deployed_on",evidence:"丙机已部署测试工具。"},
  {...pilot,note:uid(6),evidence:"禁止展示"},{...pilot,revision:1,evidence:"失效文案"},
  {...pilot,branch:"fix/B",evidence:"错误分支"}]};
const claim = (i) => ({id:uid(i), revision:2, text:notes[i-1].body, branch:"", certainty:"reported",
  sources:[{id:uid(i),revision:2,client:"工具甲",occurred:1794124800}] });
const clues=[{id:uid(1),revision:2,text:"重新核对 <img>"},
  {id:uid(1),revision:1,text:"失效文案"},{id:uid(6),revision:2,text:"禁止展示"}];
const handover = {updates:clues.map(c=>({...c,kind:"revised"})),sites:[site],progress:[claim(1), {...claim(6)}, {...claim(2),revision:1,text:"失效文案"},
    {...claim(1),branch:"main",text:"错误分支"}],
  blockers:[claim(2)], todos:[claim(3)], environment:[claim(2)], entities:notes.slice(3,5).map(n=>({...n,name:n.title})),
  relations:[{source:uid(4),target:uid(5),source_revision:2,target_revision:2,kind:"planned_on",status:"inferred",branch:"",
    evidence:"试验设备清单 <img>",note:uid(1),revision:2}],
  conflicts:[{left:uid(2),right:uid(3),left_revision:2,right_revision:2,reason:"检查要求有差异"}]};
async function exercise(browser,theme) {
  const p=await browser.newPage({viewport:{width:1440,height:940},reducedMotion:"reduce"});
  p.setDefaultTimeout(3500);
  const errors=[], writes=[];
  p.on("pageerror", e=>errors.push(e.message));
  const state={project:"演示", user:"演示人",notes, clients:[],calls:[],library:{},prefs:{theme,mode:theme==="b"?"dark":"light"}};
  let formal=[notes[6]], history=[];
  const group={topic:"青枫",links:[structuredClone(proposal)],active:0,handover};
  let groups=[group];
  const decisions=[];
  const overview={owner:state.user,project:state.project,mode:"managed",generation:3,exceptions:{capture:true},
    connections:[],providers:[],learning:{queue:{},items:[]},usage:{total_tokens:0},events:{},managed:{}};
  const entry={id:uid(1),revision:2,bucket:"project",topic:"青枫",reason:"项目依据 <img>",updated:1794124800,excluded:false};
  overview.curator={enabled:true,projects:1,filed:21,directories:1,processed:21,linked:1,candidates:20,themed:21,updated:1794124800,waiting:2};
  overview.curator.history={total:17,authorized:16,original:4,excerpt:3,concepts:2,eligible:9,
    planned:6,completed:4,waiting:2,failed:1,cross:3,counts:{scope:1,sensitive:4,location:3,format:0,unknown:99}};
  overview.curator.horizon={scanned:21,eligible:8,batches:3,clusters:2,categories:2,classified:7,
    waiting:0,watching:1,done:1,failed:1,tokens:null};
  overview.curator.brain={enabled:true,runs:2,completed:1,waiting:1,failed:0,expanded:1,filed:1,recent:[
    {state:"done",goal:"project",step:"decide",action:"expand",sources:3,added:1,tokens:152,updated:1794124800,
      steps:[{step:"plan",provider:"astra",status:"ok",tokens:50},{step:"extract",provider:"flash",status:"ok",tokens:72},
        {step:"decide",provider:"astra",status:"ok",tokens:30}]},
    {state:"queued",goal:"theme",step:"extract",action:"delegate",sources:2,added:0,tokens:null,steps:[],updated:1794124700}]};
  overview.catalog={enabled:true,total:32,processed:32,counts:{project:31},excluded:0,restricted:1,updated:entry.updated};
  overview.recovery_hints=clues.map(c=>({...c,kind:"related"}));
  overview.connections=["甲","乙","丙","丁"].map((name,i)=>({
    computer:name+"机",client:name+"端",agent:"演示助手",program:i%2?"Hermes":"Codex",
    id:uid(i+1),events:i===1?1:0,paired:true,effective:i!==3,enabled:i!==3,
    activity:i===2?null:{received:1794124800,started:4,finished:4,skipped:1,accepted:1,pending:i===0?2:0,waiting:0}
  }));
  overview.connections[0].activity.reasons={missing_event:1,untrusted:2,unavailable:3,scope:4,
    unqualified:5,incomplete:6,branch:7,consent:8,unverified:99};
  overview.connections[3].activity.reasons={branch:0,untrusted:-1,consent:"2",unverified:99};
  overview.learning.items=[{...overview.connections[1],client_id:uid(2),id:uid(9),status:"ignored",reason:"信息不足",created:notes[0].updated}];
  let conflict=false, delayed;
  Object.assign(overview,{suspended:false,settings_version:"a".repeat(64),cadence:{review_days:7,conflict_days:1},
    archive:{available:true,enabled:false,pending:false,count:0,error:""},
    filing:{targets:["编研"],topics:["青枫"],rules:[],recent:[
      {note:uid(1),revision:2,title:"测试进度",source:"演示",target:"编研",state:"filed",topic:"青枫",reason:"已授权项目"},
      {note:uid(1),revision:2,title:"外部进度",source:"远帆",target:"演示",state:"filed",topic:"青枫",reason:"授权引用",excerpt:"只读片段 <img>"},
      {note:uid(4),revision:2,title:"不可见引用",source:"别处",target:"第三空间",state:"filed",topic:"青枫",reason:"授权引用"},
      {note:uid(2),revision:2,title:"部署时间",source:"演示",target:"",state:"review",topic:"",reason:"存在多个候选项目"}
    ]}});
  const loc=s=>p.locator(s);
  async function shot(name) {
    await p.evaluate(()=>document.fonts.ready);
    const geometry=await p.evaluate(()=>Array.from(document.querySelectorAll("html,#page,.pd-handover,.pd-site-grid,.pd-site-note,.pd-indirect,.pd-steps,.pd-anchors,.pd-point,.pd-ref,.au-connection,.au-diagnostics dl > div,.ac-col,.au-settings,.au-settings input,.au-settings select,.au-settings button"))
      .filter(el=>el.clientWidth).map(el=>{
        const {x,y,width,height}=el.getBoundingClientRect();
        return {node:el.className||el.tagName,x,y,width,height,overflow:el.scrollWidth-el.clientWidth};
      }));
    if(out){
      await p.screenshot({path:path.join(out,theme+"-"+name+".png")});
      fs.writeFileSync(path.join(out,theme+"-"+name+".json"),JSON.stringify(geometry));
    }
    assert.deepEqual(geometry.filter(g=>g.overflow>2),[]);
  }
  await p.route("**/*",r=>{
    const q=r.request(), url=new URL(q.url()), key=url.pathname.replace(/^\/v1/,"");
    assert.equal(url.hostname,"studio.invalid");
    if(key==="/" || /^\/[a-z]+\.(js|css)$/.test(key))
      return r.fulfill({path:path.join(__dirname,"../studio",key==="/"?"index.html":key)});
    const json=data=>r.fulfill({json:data});
    if(key==="/login") return json({token:"fixture"});
    if(key==="/studio/session") return json({session:"fixture"});
    if(key==="/studio/state") return json(state);
    if(key==="/studio/agent") return json({plans:[],watch:false,worker:{running:true}});
    if(key==="/studio/automation") {
      const body=q.postDataJSON();
      if(body.op==="overview") return json(overview);
      if(body.op==="astra_full")return json({total:3,states:{done:1,failed:1},usage:{calls:2,tokens:123,unknown:1,connect_errors:1},
        coverage:{analyzed:1,with_evidence:1,remaining:2},
        failures:[{reason:"http502",elapsed_ms:450,tokens:null,refs:[support(3),support(6)]}],
        masks:{credential:1},items:[
        {...support(1),domain:"业务分析",role:"规则",period:"阶段性",applies:"业务规范",subject:"青枫",evidence:1,masks:["credential"]},
        {...support(6),domain:"禁止展示",role:"规则"}]});
      if(body.op==="astra_reasons")return json({ready:0,items:[
        {...support(2),reason:"scope_write"},{...support(6),reason:"sensitive"}]});
      if(body.op==="curator"){
        const {offset,limit,group,state}=body;
        assert.equal(limit,20);
        if(group) assert.deepEqual([group,state],["青枫",state==="linked"?"linked":"candidate"]);
        const path=["研发","桌面端","测试"];
        if(body.path) assert.deepEqual(body.path,path);
        const ref={id:uid(1),revision:2}, timeline=[ref];
        const item={id:uid(2),revision:2,steps:["核对资料","整理主题"],model:"本地",themes:["桌面端"],
          brain:{action:"candidate",topic:"桌面回归 <img>",peer:uid(1)},
          supports:timeline,project:{name:"青枫",state:"candidate",reason:"待确认 <img>"}};
        const groups=[{name:"青枫",state:"candidate",count:20,timeline},
          {name:"禁止展示",state:"theme",count:1,timeline:[{...ref,id:uid(6)}]}];
        const profiles=[{name:"青枫",branch:"",count:1,automatic:true,aliases:["合成别名"],timeline,
          fields:[{label:"目标",refs:timeline},{label:"禁止展示",refs:[{id:uid(7),revision:2}]}]}];
        if(body.path || state==="linked") return json({offset,more:false,items:entry.excluded?[]:
          [{...item,id:entry.id,paths:[path],project:{name:"青枫",state:"linked",auto:true,reason:"依据一致"}}]});
        const categories=[{path,origin:"astra",refs:timeline},{path:["本地 <img>"],origin:"local",refs:timeline},
          {path:["禁止展示"],origin:"local",refs:[{...ref,id:uid(6)}]}];
        const plan={goal:"evolution",state:"watch",action:"watch",next:"expand",depth:2,
          updated:1794124800,refs:timeline,tokens:68};
        const agenda=[plan,{...plan,state:"failed",action:"",next:"",tokens:null},
          {...plan,goal:"conflict",refs:[{...ref,revision:1}]}];
        return json({offset,profiles,categories,agenda,directories:[{path,count:1}],groups,more:!offset&&!group,items:offset?[{...item,project:null,model:"第二页",history:"concepts"}]:
          [group?item:{...item,project:null,history:"excerpt"},{...item,revision:1},{...item,supports:[{...ref,id:uid(6)}]}]});
      }
      if(body.op==="catalog"){
        const {bucket,offset,limit}=body;
        assert.equal(limit,30);
        const items=offset ? [{...entry,id:uid(2)}] : (bucket==="excluded")===entry.excluded ?
          [entry,{...entry,revision:1},{...entry,id:uid(6)}] : [];
        return json({offset,items,more:!offset&&!bucket});
      }
      if(body.op.startsWith("catalog_")){
        assert.deepEqual(body,{op:entry.excluded?"catalog_restore":"catalog_exclude",note:entry.id,revision:2,generation:3});
        entry.excluded=!entry.excluded;
        overview.catalog.excluded=Number(entry.excluded);
        overview.catalog.counts.project=31-overview.catalog.excluded;
        return json(overview);
      }
      if(body.op==="preview") return json({current:overview.mode,mode:body.mode,generation:overview.generation,
        providers:[],connections:[],exceptions:{briefs:[],private:0,processing:0},fingerprint:"b".repeat(64),active:3,note:"合成预演"});
      const {op,settings_version,generation,consent,...args}=body;
      assert.equal(settings_version,overview.settings_version);
      assert.equal(generation,3);
      assert.equal(consent,true);
      writes.push(body);
      overview.settings_version=String(writes.length).repeat(64);
      if(conflict) {
        overview.filing.targets=[];
        overview.archive.available=false;
        return r.fulfill({status:409,json:{}});
      }
      if(op==="archive"){
        assert.deepEqual(args,{enabled:!overview.archive.enabled});
        overview.archive.enabled=args.enabled;
      } else if(op==="cadence"){
        assert.deepEqual(args,{review_days:5,conflict_days:2});
        overview.cadence=args;
      } else if(op==="file_rule"){
        assert.deepEqual(args,{topic:"青枫",target:"编研"});
        overview.filing.rules.push({...args,id:uid(8)});
      } else if(op==="unfile_rule"){
        assert.deepEqual(args,{id:uid(8)});
        overview.filing.rules=[];
      } else assert.fail(op);
      return json({status:"ok"});
    }
    if(key==="/studio/learning") return json({version:1,enabled:true,policy:"balanced",model:"rules",
      threshold:.95,providers:[],today:{},queue:{},usage:{},total:1,offset:0,limit:20,clients:[],items:overview.learning.items});
    if(key==="/studio/discovery") {
      const data=q.postDataJSON();
      if(data.op==="overview") return json({enabled:true,groups,providers:[],version:"demo"});
      if(data.op==="accept"){
        assert.deepEqual(data,{op:"accept",ids:[uid(3)],version:"demo"});
        decisions.push(data);
        group.links[0].state="accept";
        return json({enabled:true,groups:[group],providers:[],version:"accepted"});
      }
      if(data.op==="impact"){
        assert.deepEqual(data,{op:"impact",id:uid(5),branch:""});
        const edge={...handover.relations[0],topic:"青枫"};
        const first={...edge,source:uid(9),target:uid(4),topic:"远帆",status:"confirmed",kind:"deployed_on",
          note:uid("a"),evidence:"检索服务部署在青枫。"};
        const second={...edge,status:"explicit",kind:"deployed_on",note:uid("b"),evidence:"青枫部署在乙机。"};
        const path={kind:"indirect",status:"inferred",branch:"",topic:first.topic,source:first.source,
          target:second.target,source_revision:2,target_revision:2,path:[first,second]};
        const invalid=[{kind:"planned_on"},{status:"inferred"},{topic:""},{branch:"OTHER"},{source:uid(9)},
          {source_revision:3},{target_revision:1},{note:uid(6)},{revision:3}].map(patch=>({
            ...path,path:[first,{...second,...patch,evidence:"不完整路径"}]}));
        return json({relations:[edge,path,...invalid,{...path,path:[first,second,first]},{...edge,kind:"deployed_on",topic:"石桥",status:"explicit",evidence:"部署原句"},
          {...edge,branch:"main",evidence:"错误分支"},{...edge,target_revision:4,evidence:"过期端点"}]});
      }
      assert.deepEqual(data,{op:"handover",topic:"青枫",branch:data.branch});
      if(data.branch==="fix/a") { delayed=r; return; }
      if(data.branch==="old") return r.fulfill({status:422,json:{}});
      assert.equal(data.branch,"fix/A");
      return json({handover:{progress:[{...claim(7),branch:"fix/A"},claim(1)]}});
    }
    if(key==="/studio/record-history/"+uid(7)) return json({version:1,items:history});
    if(key==="/studio/dossier") return json({version:1,items:formal});
    for(const i of ["a","b"]) if(key==="/studio/history/"+uid(i))
      return json([{...notes.find(n=>n.id===uid(i)),actor:"合成来源"}]);
    if(key==="/studio/history/"+uid(8)) return json([{...notes[7],actor:"合成来源"}]);
    if(key==="/studio/history/"+uid(1)) return json([{...notes[0],actor:"合成来源"}]);
    return json({});
  });
  await p.goto((theme==="a"?"http":"https")+"://studio.invalid/#fixture");
  await navigate(p,"projects");
  await loc("#discovery [data-topic]").click();
  const panel=loc("#discovery .pd-handover");
  assert.match(await panel.innerText(),/回归测试[\s\S]*缺少旧版[\s\S]*补齐旧版/);
  assert.doesNotMatch(await panel.textContent(),/禁止展示|错误分支|失效文案/);
  await panel.locator('[data-part=progress] summary').first().press("Enter");
  const updates=panel.locator("[data-part=updates]");
  async function checkClue(root,reason){
    assert.equal(await root.locator(".source-clue").count(),1);
    assert((await root.innerText()).includes(reason+" · 重新核对 <img>"));
    assert.equal(await root.locator("img").count(),0);
    await root.locator(".source-clue button").click();
    await loc("#modal .version h3").getByText("青枫测试").waitFor();
    await p.keyboard.press("Escape");
  }
  await checkClue(updates,"记录修订");
  await shot("project");
  const sites=panel.locator(".pd-sites");
  await sites.scrollIntoViewIfNeeded();
  assert.match(await sites.innerText(),/丙机[\s\S]*试运行安排[\s\S]*计划部署[\s\S]*已部署记录/);
  assert.doesNotMatch(await sites.innerText(),/已上线|失效文案|错误分支|禁止展示/);
  assert.equal(await sites.locator("button").count(),3);
  await shot("sites");
  await sites.locator("[data-site-kind=pilot] button").click();
  await loc("#modal .version").getByText("试运行决定").waitFor();
  await p.keyboard.press("Escape");
  await panel.locator('[data-part=progress] button').click();
  await loc("#modal .version").waitFor();
  await p.keyboard.press("Escape");
  await panel.getByText("测试环境 与 发布前检查").click();
  await panel.locator(".pd-context > summary").click();
  await panel.getByText(/推断待核对.*计划部署于/).click();
  assert.match(await panel.innerText(),/检查要求有差异[\s\S]*试验设备清单 <img>/);
  assert.equal(await panel.locator("img").count(),0);
  await panel.locator(".pd-context").scrollIntoViewIfNeeded();
  await shot("relations");
  await panel.getByText(/乙机 · 查看影响/).click();
  const impact=panel.locator(".pd-impact").last();
  await impact.getByText("部署原句").waitFor();
  assert.match(await impact.innerText(),/部署依据[\s\S]*石桥[\s\S]*部署计划[\s\S]*青枫/);
  assert.doesNotMatch(await impact.innerText(),/错误分支|过期端点/);
  await impact.scrollIntoViewIfNeeded();
  await shot("impact");
  const paths=impact.locator(".pd-indirect");
  assert.equal(await paths.locator("summary").count(),1);
  await paths.getByText("检索服务 → 青枫 → 乙机").click();
  assert.match(await paths.innerText(),/远帆[\s\S]*检索服务部署在青枫。[\s\S]*青枫部署在乙机。/);
  assert.doesNotMatch(await impact.innerText(),/不完整路径/);
  await paths.scrollIntoViewIfNeeded();
  await shot("path");
  async function openBoth(area) {
    assert.equal(await area.locator("button").count(),2);
    for(const title of ["服务配置","设备配置"]){
      await area.getByText(title+" · v2").click();
      await loc("#modal .version h3").getByText(title).waitFor();
      await p.keyboard.press("Escape");
    }
  }
  await openBoth(paths);
  const anchors=loc(".pd-anchors");
  await anchors.scrollIntoViewIfNeeded();
  await shot("anchors");
  await openBoth(anchors);
  const acceptLink=loc('[data-discover="accept"]');
  group.links[0].anchors[1].revision=1;
  await loc("[data-discover=overview]").click();
  await loc("#discovery").getByText(/关联依据已变化/).waitFor();
  assert.equal(await acceptLink.count(),0);
  assert.equal(decisions.length,0);
  group.links[0]=structuredClone(proposal);
  await loc("[data-discover=overview]").click();
  await acceptLink.click();
  await loc("[data-discover=reset]").waitFor();
  assert.equal(decisions.length,1);
  delete group.links[0].anchors;
  await loc("[data-discover=overview]").click();
  await anchors.getByText("关联依据 · 1 条").waitFor();
  const query=loc(".pd-query input");
  await query.fill("fix/a");
  const sent=p.waitForRequest(q=>q.url().endsWith("/studio/discovery") && q.postDataJSON().branch==="fix/a");
  await query.press("Enter");
  await sent;
  await query.fill("fix/A");
  await query.press("Enter");
  await panel.getByText("精确分支的测试已完成。").waitFor();
  await delayed.fulfill({json:{handover:{progress:[]}}});
  assert.match(await panel.innerText(),/fix\/A[\s\S]*精确分支/);
  assert.doesNotMatch(await panel.innerText(),/桌面端/);
  await query.fill("old");
  await query.press("Enter");
  await loc(".pd-reader").first().getByText(/暂时无法核对该分支/).waitFor();
  await loc("[data-handover]").click();
  await loc("#pd-formal").getByText("精确分支的测试已完成。").waitFor();
  await shot("branch");
  group.handover={progress:[],sites:[{...site,links:[pilot]}]};
  await loc("[data-discover=overview]").click();
  await panel.getByText(/0 个实体/).waitFor();
  assert.match(await sites.innerText(),/试运行安排/);
  assert.doesNotMatch(await sites.innerText(),/计划部署|已部署/);
  await shot("pilot");
  group.handover={progress:[],sites:[]};
  await loc("[data-discover=overview]").click();
  await sites.waitFor({state:"detached"});
  delete group.handover;
  await loc("[data-discover=overview]").click();
  await panel.waitFor({state:"detached"});
  const other={...note("c","远帆进度","另一个项目"),record:{...notes[6].record,topic:"远帆",branch:"release"}};
  formal=[other,{...other,id:uid("d"),record:{...other.record,branch:"draft"}},notes[6]];
  groups=[group,{topic:"飞羽看板",links:[],active:0}];
  const project=topic=>loc("#discovery [data-topic]").filter({hasText:topic});
  async function draftFor(topic,name){
    await loc("#addRecord").click();
    assert.equal(await loc("#edit [name=topic]").inputValue(),topic);
    assert.equal(await loc("#edit [name=branch]").inputValue(),"");
    assert(await loc("#withRecord").isChecked());
    assert(await loc('#edit [name=scope][value=private]').isChecked());
    if(name) await shot(name);
    await p.keyboard.press("Escape");
  }
  await navigate(p,"home");
  await navigate(p,"projects");
  await project("飞羽看板").waitFor();
  assert.equal(await loc("#topics").inputValue(),"远帆");
  await loc("#branches").selectOption("draft");
  const when="2025-05-06T12:34:56";
  await loc("#asOf").fill(when);
  await loc("[data-discover=overview]").click();
  await loc("#discovery:not([inert]) [data-topic]").first().waitFor();
  assert.equal(await loc("#branches").inputValue(),"draft");
  assert.equal(await loc("#asOf").inputValue(),when);
  await project("青枫").click();
  assert.equal(await loc("#topics").inputValue(),"青枫");
  assert.equal(await loc("#branches").inputValue(),"fix/A");
  assert.equal(await loc("#asOf").inputValue(),"");
  assert.doesNotMatch(await loc("#milestones").innerText(),/远帆/);
  await draftFor("青枫");
  const old={...notes[6],revision:1,kind:"decision",title:"数据存储方案",body:"决定采用甲方案。",
    record:{...notes[6].record,stage:"decided",evidence:"决定记录"}};
  const reason="原因：甲方案无法离线运行。";
  const current={...old,revision:2,body:"放弃甲方案，改用乙方案。"+reason,
    decision_change:{previous_revision:1,reason,field:"body"}};
  async function basis(items,expected,name){
    history=items;
    await loc("#milestones .milestone button").filter({hasText:"证据版本"}).click();
    await loc("#recordHistory .evidence-card").first().waitFor();
    const label=loc("#recordHistory .decision-basis");
    assert.equal(await label.count(),expected?1:0);
    const headers=await loc("#recordHistory .evidence-card > strong").allTextContents();
    if(!expected) assert.doesNotMatch(headers.join(" "),/已被/);
    if(items[0].revision!==2 || items[0].owner!=="演示人")
      assert.doesNotMatch(headers.join(" "),/当前版本/);
    if(expected){
      assert.match(headers[0],/v2 · 当前版本 · 已生效/);
      assert.match(headers[1],/v1 · 历史版本 · 当时已生效 · 已被 v2 替代/);
      assert.match(await label.innerText(),/本版替代 v1/);
      assert((await label.textContent()).includes(expected));
      assert.equal(await label.locator("img").count(),0);
    }
    if(name) await shot(name);
    await p.keyboard.press("Escape");
  }
  await basis([current,old],"正文原句 · "+reason,"decision");
  const literal="原因：<img src=x> 不受支持。";
  await basis([{...current,record:{...current.record,evidence:literal},
    decision_change:{previous_revision:1,reason:literal,field:"evidence"}},old],"证据原句 · "+literal);
  for(const items of [[current],[old],[{...current,revision:3,owner:"其他人"},current],
      [{...current,revision:3},old],[{...current,decision_change:null},old],
      [{...current,body:"已修改"},old],[current,{...old,status:"draft"}],[current,{...old,owner:"其他人"}],
      ...[{topic:"远帆"},{branch:"release"},{stage:"proposed"}].map(patch=>[current,{...old,record:{...old.record,...patch}}])])
    await basis(items);

  await loc("#asOf").fill(when);
  await project("飞羽看板").click();
  assert.equal(await loc("#topics").inputValue(),"飞羽看板");
  assert.equal(await loc("#branches option").count(),0);
  assert.equal(await loc("#asOf").inputValue(),"");
  assert(await loc("#replay").isHidden());
  assert.equal(await loc("#milestones").innerText(),"该项目暂无正式里程碑。");
  await shot("no-milestone");
  await draftFor("飞羽看板","new-record");
  await loc("#topics").selectOption("远帆");
  assert.equal(await loc("#discovery [data-topic][aria-pressed=true]").count(),0);
  assert.equal(await loc("#topics [data-temporary]").count(),0);
  assert(await loc("#replay").isVisible());
  assert.equal(await loc("#branches").inputValue(),"release");
  await draftFor("远帆");
  formal=[];
  await navigate(p,"home");
  await navigate(p,"projects");
  await project("飞羽看板").waitFor();
  await draftFor("");
  await project("飞羽看板").click();
  assert.match(await loc("#milestones").innerText(),/飞羽看板.*该项目暂无正式里程碑/);
  await draftFor("飞羽看板");
  await navigate(p,"home");
  await loc("#wsDetails > summary").click();
  const cat=loc(".au-catalog"), filter=cat.locator("select");
  await cat.locator("summary").click();
  await cat.getByText("下一页").click();
  await cat.getByText(/测试环境/).waitFor();
  await filter.selectOption("project");
  await cat.getByText(/青枫测试/).waitFor();
  assert.equal(await cat.locator(".au-index-row").count(),1);
  assert.equal(await cat.locator("img").count(),0);
  await cat.getByText("查看版本").click();
  await loc("#modal .version h3").getByText("青枫测试").waitFor();
  await p.keyboard.press("Escape");
  await cat.getByText("移出自动归库",{exact:true}).click();
  await cat.getByText(/本版已移出/).waitFor();
  await filter.selectOption("excluded");
  await cat.getByText("恢复归库",{exact:true}).click();
  await cat.getByText(/已恢复本版归库/).waitFor();
  await cat.locator("summary").click();
  const agent=loc(".au-curator");
  await agent.locator("summary").first().click();
  const brain=agent.locator(".au-brain");
  assert.match(await brain.innerText(),/Astra 主脑[\s\S]*152 Token[\s\S]*本地检索新增 1 条/);
  assert.deepEqual(await brain.locator("li b").allTextContents(),["Astra 规划","Flash 提炼","Astra 综合"]);
  await brain.locator("summary").click();
  const waiting=brain.locator(".au-run").last();
  assert.match(await waiting.innerText(),/排队中[\s\S]*用量未知[\s\S]*暂无模型步骤记录/);
  assert.equal(await waiting.locator("li").count(),0);
  await agent.locator(".au-outcome").waitFor();
  assert.match(await agent.locator(".au-outcome").innerText(),/候选归属 · 桌面回归 <img> · 关联下方第 1 条依据/);
  assert.match(await agent.locator(".au-horizon").innerText(),/用量未知[\s\S]*本地整理 21 条.*符合云端跨批条件 8 条/);
  const docs=agent.locator(".au-astra-full");
  await docs.locator("summary").first().click();
  await docs.getByText(/业务分析 · 1/).click();
  assert.match(await docs.innerText(),/123 Token[\s\S]*业务规范[\s\S]*敏感字段已隐藏/);
  assert.match(await docs.innerText(),/正文覆盖率[\s\S]*33\.3%.*1 \/ 3 条[\s\S]*证据段可定位 1 条.*未完成 2 条/);
  assert.match(await docs.innerText(),/1 次用量未返回[\s\S]*另有 1 次未建立连接/);
  await docs.getByText(/查看调用失败的版本 · 1 批/).click();
  assert.match(await docs.locator(".au-analysis-failures").innerText(),/不会自动重发[\s\S]*HTTP 502.*450 毫秒.*用量未知[\s\S]*发布前检查/);
  await docs.getByText(/查看未提交原因/).click();
  await docs.getByText(/写入范围待确认 · 1/).click();
  assert.match(await docs.innerText(),/停用记忆或限制入库/);
  assert.match(await docs.innerText(),/测试环境/);
  assert.doesNotMatch(await docs.textContent(),/禁止展示/);
  await docs.locator("summary").first().click();
  const coveragePanel=agent.locator(".au-history-slot .au-history");
  await coveragePanel.locator("summary").click();
  const report=await coveragePanel.innerText();
  assert.match(report,/私人历史 17 条.*符合条件 9 条.*跨批综合成功涉及 3 条/);
  assert.match(report,/固定授权收据覆盖 16 条[\s\S]*原通道 4 条.*安全片段 3 条.*仅主题词 2 条/);
  assert.match(report,/敏感内容 4 条[\s\S]*路径或网络位置 3 条[\s\S]*规划成功 6 条.*综合完成 4 条/);
  assert.doesNotMatch(report,/格式限制|99/);
  assert.match(await agent.locator(".au-material").innerText(),/安全片段/);
  await coveragePanel.locator("summary").click();
  const agenda=agent.locator(".au-agenda"), categories=agent.locator(".au-categories");
  await agenda.locator("summary").click();
  assert.match(await agenda.innerText(),/变化追踪 · 等待新证据[\s\S]*68 Token[\s\S]*下一步 · 扩大检索/);
  assert.doesNotMatch(await agenda.innerText(),/冲突核对/);
  assert.doesNotMatch(await agenda.locator(".au-run").last().innerText(),/下一步|整理动作/);
  await agenda.locator(".au-origin button").first().click();
  await loc("#modal .version h3").getByText("青枫测试").waitFor();
  await p.keyboard.press("Escape");
  await categories.locator("summary").click();
  assert.equal(await categories.locator("[data-category]").count(),2);
  assert.equal(await categories.locator("img").count(),0);
  await categories.locator("[data-category]").first().click();
  await agent.getByText(/归库 · 研发 › 桌面端 › 测试/).waitFor();
  await agent.locator("[data-all]").click();
  const profile=agent.locator(".au-profile");
  await profile.locator("summary").first().click();
  await profile.getByText(/目标 ·/).click();
  assert.match(await profile.innerText(),/自动归档[\s\S]*合成别名[\s\S]*桌面端已完成回归测试/);
  assert.doesNotMatch(await profile.textContent(),/禁止展示/);
  await profile.getByText(/分支时间线/).click();
  await profile.locator("[data-profile]").click();
  await agent.getByText(/自动归档项目/).waitFor();
  await agent.locator("[data-all]").click();
  for(const name of ["研发","桌面端"]) await agent.locator(".au-tree").getByText(name,{exact:true}).click();
  await agent.locator("[data-path]").click();
  await agent.getByText(/归库 · 研发 › 桌面端 › 测试/).waitFor();
  p.once("dialog",dialog=>dialog.accept());
  await agent.locator("[data-remove]").click();
  await cat.getByText("恢复归库",{exact:true}).click();
  await cat.getByText(/已恢复本版归库/).waitFor();
  await agent.locator("[data-all]").click();
  await agent.locator("[data-group]").click();
  await agent.getByText("时间线依据").click();
  assert.match(await agent.innerText(),/候选项目.*青枫[\s\S]*核对资料 → 整理主题/);
  assert.doesNotMatch(await agent.innerText(),/禁止展示/);
  assert.equal(await agent.locator("article").count(),1);
  assert.equal(await agent.locator("img").count(),0);
  await agent.locator("article").getByText(/青枫测试/).click();
  await loc("#modal .version h3").getByText("青枫测试").waitFor();
  await p.keyboard.press("Escape");
  await agent.locator("[data-all]").click();
  await agent.getByText("下一页").click();
  await agent.getByText("第二页").waitFor();
  assert.match(await agent.locator(".au-material").innerText(),/仅主题词/);
  await agent.locator("summary").first().click();
  const hints=loc("#wsAutomation .au-recovery");
  await hints.locator("summary").click();
  await checkClue(hints,"可能相关");
  await loc("#wsAutomation [data-cmd=captureStatus]").click();
  const sources=loc("[data-source-id]");
  await sources.first().waitFor();
  assert.equal(await sources.count(),4);
  assert.match(await sources.nth(0).innerText(),/待投递 2/);
  assert.match(await sources.nth(2).innerText(),/尚未收到上报/);
  assert.match(await sources.nth(3).innerText(),/来源已关闭/);
  const diagnostic=sources.first().locator(".au-diagnostics");
  assert.equal(await loc(".au-diagnostics").count(),1);
  assert.match(await diagnostic.innerText(),/可能重叠/);
  assert.deepEqual(await diagnostic.locator("dd").allTextContents(),[1,2,3,4,5,6,7,8].map(n=>n+" 次"));
  assert.deepEqual(await diagnostic.locator("dt").allTextContents(),["会话或轮次标识缺失、无效","子会话或身份来源受限",
    "本机身份信息暂时无法核验","工作目录或配置不符","没有适合长期保存的内容","缺少轮末同步","分支不明确或不受支持","明确拒绝或本轮暂停"]);
  await shot("sources");
  await sources.nth(1).getByText(/查看最近记录/).click();
  await loc(".lm-detail").getByText("核对该来源的上报").click();
  await loc("[data-source-id]:focus").waitFor();
  assert.equal(await loc("[data-source-id]:focus").getAttribute("data-source-id"),uid(2));
  await p.keyboard.press("Escape");
  assert.deepEqual(writes,[]);
  let accept=false;
  const dialogs=[];
  p.on("dialog",dialog=>{
    dialogs.push(dialog.message());
    return accept ? dialog.accept() : dialog.dismiss();
  });
  const settings=loc(".au-settings"), ready=()=>loc("#agentConsole:not([aria-busy]) .au-settings").waitFor();
  async function reloadSettings() {
    await navigate(p,"advanced");
    await ready();
    await loc("#settingsAdvanced").waitFor();
  }
  await reloadSettings();
  const archive=loc('[data-setting=archive]'), cadence=loc('[data-setting=cadence]'), rule=loc('[data-setting=file_rule]');
  await shot("advanced");
  for (const form of [rule,cadence]) {
    const controls=await form.locator("select,input,button").evaluateAll(nodes=>nodes.map(n=>n.getBoundingClientRect().toJSON()));
    assert.equal(controls.length,3);
    for(let i=1;i<3;i++){
      assert(Math.abs(controls[i].top-controls[0].top)<1);
      assert.equal(controls[i].height,40);
      assert.equal(controls[i].left-controls[i-1].right,12);
    }
  }
  await settings.locator(".au-destinations > summary").click();
  assert.match(await settings.innerText(),/已归库.*演示 → 编研/);
  assert.match(await settings.innerText(),/待核对/);
  const remote=loc("[data-reference]");
  assert.doesNotMatch(await settings.textContent(),/只读片段|不可见引用/);
  await remote.locator("summary").click();
  await remote.getByText("只读片段 <img>").waitFor();
  assert.equal(await remote.locator("img, [data-cmd^=historyFor]").count(),0);
  await shot("settings");
  await remote.locator("summary").click();
  await remote.locator("[role=status] p").waitFor({state:"detached"});
  overview.filing.recent.splice(1,1);
  await remote.locator("summary").click();
  await remote.getByText(/引用已变化/).waitFor();
  assert.doesNotMatch(await settings.textContent(),/只读片段/);
  await settings.getByText("版本依据").first().click();
  await loc("#modal .version").waitFor();
  await p.keyboard.press("Escape");
  await archive.click();
  await ready();
  assert.match(dialogs.at(-1),/EternityX 服务器.*退出登录/);
  for (const text of [dialogs.at(-1), await settings.innerText()])
    assert.match(text,/已授权且来源可核验的当前私人存量记忆.*敏感和受限内容不入档.*仅有云端授权不会自动开启/);
  assert.equal(writes.length,0);
  accept=true;
  await archive.click();
  await ready();
  assert.match(await archive.innerText(),/关闭并清理/);
  const coverage=settings.locator(".au-coverage");
  assert.equal(await coverage.count(),0);
  const initial=overview.archive;
  const sample={...initial,count:2,coverage:{total:17,scope:12,content:3,conflict:0,reasons:{format:1,sensitive:2},path:"不可展示路径"}};
  async function refreshArchive(data) {
    overview.archive=data;
    await reloadSettings();
    assert.doesNotMatch(await settings.textContent(),/不可展示路径/);
  }
  await refreshArchive(sample);
  assert.match(await coverage.innerText(),/17 条.*条件未满足 12 条.*内容限制 3 条.*冲突待确认 0 条/);
  await settings.locator(".au-exclusions").waitFor();
  assert.match(await settings.innerText(),/格式限制 1 条 · 敏感内容 2 条/);
  await coverage.scrollIntoViewIfNeeded();
  await shot("coverage");
  for(const patch of [{available:false},{enabled:false},{pending:true},{error:"archive_unavailable"},
    {count:1},{count:undefined},{coverage:{...sample.coverage,conflict:undefined}},
    {coverage:{...sample.coverage,scope:13,conflict:-1}}]){
    await refreshArchive({...sample,...patch});
    assert.equal(await coverage.count(),0);
  }
  await refreshArchive(initial);
  accept=false;
  await navigate(p,"settings");
  await loc("#agentConsole [data-setting=suspend]").click();
  await ready();
  assert.match(dialogs.at(-1),/保留既有授权、计划、建议和档案/);
  assert.equal(writes.length,1);
  await reloadSettings();
  accept=true;
  await archive.click();
  await ready();
  assert.match(dialogs.at(-1),/清理受管 Markdown/);
  await cadence.locator("[name=review_days]").fill("5");
  await cadence.locator("[name=conflict_days]").fill("6");
  await cadence.locator("button").click();
  await loc(".ac-error").filter({hasText:"冲突间隔"}).waitFor();
  assert.equal(writes.length,2);
  await cadence.locator("[name=conflict_days]").fill("2");
  await cadence.locator("button").click();
  await ready();
  assert.equal(await cadence.locator("[name=review_days]").inputValue(),"5");
  await rule.locator("[name=topic]").selectOption("青枫");
  await rule.locator("[name=target]").selectOption("编研");
  await rule.locator("button").click();
  await ready();
  assert.match(dialogs.at(-1),/仅建立本人可见的私人引用.*不共享/);
  for (const text of [dialogs.at(-1), await settings.innerText()])
    assert.match(text,/授权后本人主会话.*已配对客户端.*学习回执.*普通 API 写入不会自动归库.*项目不明确.*只保留在原库/);
  await loc("[data-setting=unfile_rule]").click();
  await ready();
  assert.match(dialogs.at(-1),/立即隐藏/);
  conflict=true;
  await archive.click();
  await ready();
  assert.match(await settings.innerText(),/设置已变化/);
  assert.equal(await rule.count(),0);
  assert.equal(await archive.count(),0);
  assert.deepEqual(writes.map(w=>w.op),["archive","archive","cadence","file_rule","unfile_rule","archive"]);
  overview.mode="paused";
  overview.archive.available=true;
  overview.filing.targets=["编研"];
  await reloadSettings();
  await settings.getByText(/仅本地或智能托管模式/).waitFor();
  assert.equal(await settings.locator("form[data-setting] button:not([disabled])").count(),0);
  assert(await cadence.locator("input").first().isDisabled());
  delete overview.archive; delete overview.cadence; delete overview.filing; delete overview.settings_version;
  await reloadSettings();
  await settings.getByText(/无法核对设置版本/).waitFor();
  assert.equal(await settings.locator("button[data-setting]:enabled, form[data-setting] :enabled:is(input,select,button)").count(),0);
  await loc("#settingsMaintenance").waitFor();
  await loc("[data-ac=watch]").waitFor();
  assert.deepEqual(errors,[]);
  await p.close();
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",args:["--disable-background-networking"]});
  try {for(const theme of ["a","b"]) await exercise(browser,theme);}
  finally {await browser.close();}
  console.log("Studio handover desktop contracts passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
