// Fully intercepted desktop contract tests. No real profile, login or model.
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const navigate = require("./navigation.cjs");
const out = process.env.AGENT_OUT;
if (out) fs.mkdirSync(out, { recursive: true });
const id = i => i.toString(16).padStart(32, "0");
const time = "2026-12-16T02:53:10Z";
const channel = i => ["codex", "hermes"][i % 2];

const row = (k, status, extras = {}) => ({
  id: id(200 + k), status, action: "add", client: "样例凭证", client_id: id(k%2+1), channel: channel(k),
  device: k % 2 ? "测试工作站" : "测试笔记本", origin: "user", kind: "preference",
  title: "记录 " + k, body: "每次校对后保留原始版本。", evidence: "以后都要保留校对前的版本。",
  reason: "已确认长期偏好，达到自动生效阈值。", confidence: 0.97,
  occurred_at: "2026-12-16T02:52:01Z", created: time, updated: time,
  note: id(500 + k), revision: 1, previous_revision: 0, previous: "", conflict: false,
  can_approve: status === "pending", can_retry: status === "failed", can_undo: status === "added",
  can_restore: status === "updated", model: "rules", failure: "", attempts: 1, ...extras,
});

async function exercise(browser, theme, mode, width) {
  const height = {1180:760,1366:768,1440:900,1660:960}[width];
  const p = await browser.newPage({ viewport: { width, height }, reducedMotion: "reduce" });
  p.setDefaultTimeout(4500);
  const root = "https://studio.invalid/";
  const tag = [theme, mode, width].join("-");
  const logs = [], errors = [], writes = [], responses = [];
  let records = [], fail = 0, broken = false, hold = false, held;
  const prefs = { theme, mode };
  const model = {
    version: 1, enabled: false, policy: "balanced", threshold: .94, model: "rules", sources: [],
    providers: [{key:"rules",label:"规则",available:true},{key:"flash",label:"示例模型",available:false}],
    usage: { calls: 0, input_tokens: null, output_tokens: null, total_tokens: null, unknown: 0 },
    today: { added: 0, updated: 0, ignored: 0, merged: 0, pending: 0, retired: 0, undone: 0 },
    queue: { queued: 0, running: 0, failed: 0, oldest_seconds: 0 },
    clients: ["写作工具", "巡检助手", "旧凭证"].map((client, i) => ({
      id: id(i + 1), client, enabled: false, channel: "api", device: "",
      events: 0, updated: "", eligible: i !== 2,
    })),
  };
  const state = { version: 1, user: "演示成员", project: "示例项目", prefs, notes: [], calls: [], clients: [] };
  const loc = s => p.locator(s);
  const act = cmd => loc('[data-learn="' + cmd + '"]');
  const lane = v => loc('[data-lane="' + v + '"]');
  const dialog = loc("#learning dialog");
  const submit = () => dialog.locator('[type="submit"]').click();
  const wait = () => p.waitForFunction(() => {
    const panel = document.getElementById("learning");
    return panel && !panel.inert && !!panel.firstElementChild;
  });
  const refresh = async () => {
    await loc('#desk [data-d="refresh"]').click();
    await wait();
  };
  const confirm = async op => {
    const n = writes.length;
    await act("confirm").click();
    await wait();
    assert.equal(writes.length, n + 1);
    assert.equal(writes.at(-1).op, op);
    return writes.at(-1);
  };
  const details = loc(".lm-detail");
  const shot = async name => {
    await p.waitForTimeout(60);
    const m = await p.evaluate(() => {
      const nodes = sel => [...document.querySelectorAll(sel)].filter(n => n.getBoundingClientRect().width > 0);
      const rect = x => {
        const {x:left,y:top,width,height}=x.getBoundingClientRect();
        return [left,top,width,height].map(Math.round);
      };
      return {
        overflow:nodes("html,#desk,#learning,.lm-head,.lm-tools,.lm-columns,.lm-detail,.lm-totals,.lm-item,dialog,.lm-dialog-body,.lm-client")
          .filter(n => n.scrollWidth > n.clientWidth + 2).map(n => n.className || n.id || n.tagName),
        geometry:nodes(".lm-head > *, .lm-head .lm-tools button,.lm-totals > *, .lm-filters button,.lm-columns > *, .lm-dialog-head > *, .lm-dialog-buttons button,dialog input")
          .map(n => [n.tagName,rect(n)]),
        edges:nodes("dialog").map(n => rect(n)),
      };
    });
    assert.deepEqual(m.overflow, [], name);
    assert(m.edges.every(([x,y,w,h]) => x >= 0 && y >= 0 && x+w <= width && y+h <= height));
    logs.push({name,width,height,...m});
    if (out) await p.screenshot({path:path.join(out, tag + "-" + name + ".png")});
  };
  p.on("pageerror", e => errors.push(e.message));
  p.on("dialog", d => d.dismiss());
  await p.route("**/*", async r => {
    const req = r.request(), uri = new URL(req.url()).pathname;
    if (!req.url().startsWith(root)) { errors.push("outside request"); return r.abort(); }
    if (/^\/(?:\w+\.(?:css|js))?$/.test(uri))
      return r.fulfill({path:path.join(__dirname,"../studio",uri === "/" ? "index.html" : uri)});
    if (uri === "/studio/session") return r.fulfill({json:{session:"example"}});
    if (uri === "/studio/state") return r.fulfill({json:state});
    if (uri === "/studio/version") return r.fulfill({json:{version:1}});
    if (uri !== "/studio/learning") return r.fulfill({json:{worker:{running:true},goals:[]}});
    assert.equal(req.method(),"POST");
    const q = req.postDataJSON();
    assert(!Object.hasOwn(q,"user") && !Object.hasOwn(q,"project"));
    if (q.op === "overview") {
      responses.push(q);
      const filtered = records.filter(i => q.lane === "all" ||
        (q.lane === "history" ? ["updated","added","undone","merged"].includes(i.status) : i.status === q.lane));
      const json = broken ? {} : { ...model, items:filtered.slice(q.offset,q.offset+q.limit), total:filtered.length, offset:q.offset, limit:q.limit };
      if (hold) return held = () => r.fulfill({json});
      return r.fulfill({json});
    }
    writes.push(q);
    assert.equal(q.version, model.version);
    if (fail) {
      const status = fail;
      fail = 0;
      return r.fulfill({status,json:{detail:"private error should not render"}});
    }
    if (q.op === "settings") {
      const {enabled,model:choice,policy,threshold}=q;
      Object.assign(model,{enabled,model:choice,policy,threshold});
    } else if (q.op === "client") {
      const c=model.clients.find(c=>c.id===q.client);
      assert(c?.eligible);
      Object.assign(c,{channel:q.channel,device:q.device,enabled:q.enabled,updated:time});
    } else {
      assert(q.ids?.length && q.ids.length <= 30);
      for (const i of records.filter(i=>q.ids.includes(i.id))) {
        if (q.op === "restore_version") {
          assert.equal(q.current_revision, i.current_revision);
          assert.equal(i.can_restore_version, true);
          i.can_restore_version = false;
        }
        i.status = {undo:"undone", restore:"restored", restore_version:"restored", approve:"added", reject:"rejected", retry:"queued"}[q.op];
        i.can_undo=i.status==="added";
        i.can_restore=i.status==="undone";
        i.can_approve=i.can_retry=false;
      }
    }
    model.version++;
    return r.fulfill({json:{ok:true,changed:q.ids?.length || 1}});
  });

  try {
    await p.goto(root + "#learning");
    await wait();
    assert.equal(new URL(p.url()).hash,"#learning");
    assert.equal(await act("toggle").getAttribute("aria-checked"),"false");
    assert.equal(await loc(".lm-totals button strong").innerText(),"未知 Token");
    await shot("off");
    await act("toggle").click();
    await p.keyboard.press("Escape");
    assert.equal(writes.length,0);
    await act("toggle").click();
    await confirm("settings");
    assert.equal(await act("toggle").getAttribute("aria-checked"),"true");
    await loc(".lm-head").locator('[data-learn="clients"]').click();
    assert(await act("client-2").isDisabled());
    await act("client-0").click();
    assert.equal(await dialog.locator('[name="channel"]:checked').count(),0);
    await dialog.locator('[value="codex"]').check();
    await dialog.locator("[name=device]").fill("   ");
    await submit();
    await dialog.getByText(/请填写来源设备/).waitFor();
    await dialog.locator("[name=device]").fill("路径/不可用");
    await submit();
    await dialog.getByText(/简短的设备名称/).waitFor();
    await dialog.locator("[name=device]").fill("测试笔记本");
    await shot("device");
    await submit();
    assert((await dialog.innerText()).includes("尾号 000001"));
    const grant = await confirm("client");
    assert.equal(grant.channel,"codex");
    assert.equal(grant.device,"测试笔记本");
    await loc(".lm-head").locator('[data-learn="settings"]').click();
    assert(await dialog.locator('[value="flash"]').isDisabled());
    await p.keyboard.press("Escape");

    model.providers[1].available = true;
    model.queue = {queued:1,running:0,failed:1,oldest_seconds:17};
    Object.assign(model.today,{added:12,updated:3,merged:5,ignored:8,pending:3});
    Object.assign(model.usage,{calls:17,input_tokens:12923,output_tokens:3752,total_tokens:16675,unknown:1});
    Object.assign(model.clients[1],{enabled:true,events:11,device:"测试工作站",channel:"hermes"});
    model.clients[0].events=19;
    model.sources=[
      {device:"测试笔记本",channel:"codex",events:16},
      {device:"旧工作站",channel:"codex",events:3},
      {device:"测试工作站",channel:"hermes",events:11},
    ];
    records = [
      row(1,"pending",{title:"交接报告的版本范围",action:"update",conflict:true,confidence:.87,previous_revision:1,
        previous:"交接时只留最新一版。",body:"交接时保留最近三版报告。",reason:"这条要求与已生效的偏好不同。",evidence:"交接报告以后请保留最近三版，方便核对变更。"}),
      row(2,"added",{title:"文档校对偏好",can_undo:false,can_restore_version:true,applied_revision:1,
        current_revision:5,current_status:"archived",current:"当前已归档的要求。<img src=x onerror=alert(1)>"}),
      row(3,"pending",{title:"展馆开放时间",origin:"assistant",reason:"来自助手的建议，尚未向用户确认。",model:"flash"}),
      row(4,"ignored",{title:"临时查询",reason:"一次性任务，不形成长期偏好。",body:"",evidence:""}),
      row(5,"failed",{title:"导出流程",reason:"",failure:"模型请求未完成。",can_retry:true}),
      row(6,"queued",{title:"周报格式",body:"",reason:"",evidence:""}),
      row(7,"pending",{title:"旧版模板",action:"merge",can_approve:false,previous:"已归档的记录。"}),
      row(8,"pending",{title:"<img src=x onerror=alert(1)>",body:"</p><script>throw Error()</script>",evidence:"<a href='https://outside.invalid'>链接</a>"}),
      row(25,"pending",{title:"A".repeat(80),previous:"A".repeat(3200),body:"长内容".repeat(600),device:"C".repeat(60),action:"merge"}),
      ...Array.from({length:16},(_,i)=>row(9+i,"added")),
    ];
    await refresh();
    await shot("recent");
    assert.match(await details.innerText(),/交接时只留最新一版/);
    assert.match(await details.innerText(),/87%/);
    await loc(".lm-head").locator('[data-learn="clients"]').click();
    assert.match(await dialog.locator(".lm-sources").innerText(),/19 条/);
    assert.match(await dialog.locator(".lm-sources").innerText(),/旧工作站/);
    assert.match(await dialog.locator(".lm-sources").innerText(),/3 条/);
    await shot("clients");
    await act("client-0").click();
    assert.equal((await confirm("client")).enabled,false);
    await loc(".lm-head").locator('[data-learn="settings"]').click();
    await dialog.locator('[name="threshold"]').fill("96");
    await dialog.locator('[value="flash"]').check();
    await shot("settings");
    await submit();
    assert.match(await dialog.innerText(),/私人信息/);
    assert.match(await dialog.innerText(),/清除这些任务及失败任务的片段/);
    const saved=await confirm("settings");
    assert.equal(saved.threshold,.96);
    assert.equal(saved.model,"flash");

    await act("next").click();await wait();
    assert.equal(await loc(".lm-item").count(),5);
    await act("prev").click();await wait();
    await lane("pending").click();await wait();
    await loc('[data-index="3"]').click();
    assert.equal(await loc("#learning img,#learning script,#learning a").count(),0);
    assert((await details.innerText()).includes("throw Error()"));
    await loc('[data-index="4"]').click();
    await shot("long-detail");
    await act("one-approve").click();
    await shot("long-approve");
    await p.keyboard.press("Escape");
    await loc("#lm-all").check();
    assert(await act("approve").isDisabled());
    await loc("#lm-all").uncheck();
    await loc('[data-pick="0"]').check();
    await loc('[data-pick="1"]').check();
    await loc('#desk [data-d="refresh"]').click();
    assert.equal(await loc('[data-pick="1"]').isChecked(),true);
    await act("approve").click();
    assert.equal(await dialog.locator(".lm-review").count(),2);
    assert.match(await dialog.innerText(),/交接时只留最新一版/);
    assert.match(await dialog.innerText(),/交接时保留最近三版报告/);
    await shot("batch");
    const approved=await confirm("approve");
    assert.deepEqual(approved.ids,[records[0].id,records[2].id]);
    assert.equal(await loc(".lm-item").count(),3);
    assert.equal(await act("one-approve").count(),0);
    await act("one-reject").click();
    fail=409;
    await confirm("reject");
    assert.match(await loc("#dkStatus").innerText(),/已变化/);
    assert.equal(await loc("#lm-all").isChecked(),false);
    await act("one-reject").click();await confirm("reject");
    await lane("history").click();await wait();
    await act("one-undo").click();await confirm("undo");
    await act("one-restore").click();await confirm("restore");
    await loc(".lm-item").filter({hasText:"文档校对偏好"}).locator("button").click();
    assert.match(await details.innerText(),/当前已停用 · v5/);
    assert.match(await details.innerText(),/目标版本 · v1/);
    await act("one-restore_version").click();
    assert.match(await dialog.innerText(),/当前已归档的要求/);
    assert.match(await dialog.innerText(),/每次校对后保留原始版本/);
    assert.match(await dialog.innerText(),/所有历史版本都会保留/);
    assert.equal(await dialog.locator("img").count(), 0);
    await shot("restore-version");
    fail=409;
    records[1].current_revision=6;
    records[1].current_status="active";
    const obsolete = await confirm("restore_version");
    assert.equal(obsolete.current_revision,5);
    assert.match(await loc("#dkStatus").innerText(),/已变化/);
    await loc(".lm-item").filter({hasText:"文档校对偏好"}).locator("button").click();
    await act("one-restore_version").click();
    assert.match(await dialog.innerText(),/当前生效 · v6/);
    const restored=await confirm("restore_version");
    assert.equal(restored.current_revision,6);
    assert.deepEqual(restored.ids,[records[1].id]);
    await lane("ignored").click();await wait();
    assert.match(await details.innerText(),/一次性任务/);
    await lane("failed").click();await wait();
    assert.match(await details.innerText(),/模型请求未完成/);
    await shot("failed");
    await act("one-retry").click();await confirm("retry");
    assert.equal(await loc(".lm-item").count(),0);
    await act("toggle").click();
    assert.match(await dialog.innerText(),/尚在排队/);
    fail=403;
    await confirm("settings");
    assert.match(await loc("#dkStatus").innerText(),/权限/);
    assert.equal(await loc(".lm-detail").count(),0);
    assert.doesNotMatch(await loc("#desk").innerText(),/private error/);
    broken=true;
    await act("reload").click();await wait();
    assert.equal(await act("toggle").count(),0);
    broken=false;
    model.user="其他成员";
    await act("reload").click();await wait();
    assert.equal(await act("toggle").count(),0);
    delete model.user;
    model.providers[1].available=false;
    await act("reload").click();await wait();
    await act("toggle").click();
    assert.match(await dialog.innerText(),/Flash 已不可用/);
    const before=writes.length;
    fail=500;
    await act("confirm").evaluate(el=>{el.click();el.click()});
    await wait();
    assert.equal(writes.length,before+1);
    assert.equal(writes.at(-1).model,"rules");
    assert.match(await loc("#dkStatus").innerText(),/未能确认/);
    assert.equal(await act("toggle").count(),0);
    await act("reload").click();await wait();
    await navigate(p,"desk");
    await loc("#desk .dk-activity").waitFor();
    hold=true;
    await loc('#desk nav [data-value="learning"]').click();
    for(let n=0;!held && n<80;n++) await p.waitForTimeout(20);
    assert(held);
    await loc('#desk nav [data-value="home"]').click();
    await loc("#desk .dk-activity").waitFor();
    await held();
    await p.waitForTimeout(100);
    assert.equal(await loc("#learning").count(),0);
    assert.equal(new URL(p.url()).hash,"#desk");
    const browserData=await p.evaluate(()=>JSON.stringify([localStorage,sessionStorage,location.href,history.state]));
    assert(!/测试笔记本|交接报告|未完成|校对/.test(browserData));
    assert(responses.length>5);
    assert.deepEqual(errors,[]);
    if(out)fs.writeFileSync(path.join(out,tag+".json"),JSON.stringify(logs));
    console.log(tag,"passed");
  } catch(e) {
    console.error(tag,errors,await loc("#dkStatus").allTextContents());
    if(out)await p.screenshot({path:path.join(out,tag+"-error.png")});
    throw e;
  } finally {await p.close()}
}

(async () => {
  const browser=await chromium.launch({
    executablePath:process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args:["--disable-background-networking"],
  });
  try {
    for(const [theme,mode,width] of [["b","light",1440],["a","dark",1366],["a","light",1180],["b","dark",1660]])
      await exercise(browser,theme,mode,width);
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
