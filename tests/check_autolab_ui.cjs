const fs = require("node:fs");
const path = require("node:path");
const {spawn, execFileSync} = require("node:child_process");

const root = path.resolve(__dirname, "..");
const prefix = process.argv[2] || "check";
const output = path.join(root, "autolab-ui-review");
fs.mkdirSync(output, {recursive: true});
const temp = fs.mkdtempSync(path.join(root, ".autolab-ui-"));
const profile = path.join(temp, "firefox");
const work = path.join(temp, "records");
fs.mkdirSync(profile);
fs.writeFileSync(path.join(profile, "user.js"), [
  'user_pref("app.update.auto", false);',
  'user_pref("datareporting.policy.dataSubmissionEnabled", false);',
  'user_pref("toolkit.telemetry.enabled", false);',
  'user_pref("network.captive-portal-service.enabled", false);',
  'user_pref("network.connectivity-service.enabled", false);',
].join("\n"));
const python = process.env.AUTOLAB_TEST_PYTHON || "python";
const mori = spawn(python, ["-B", "-m", "autolab", "mori", "--work-dir", work, "--port", "0"], {
  cwd: root, stdio: ["ignore", "pipe", "pipe"],
});
const firefox = spawn("firefox", ["--headless", "--no-remote", "--profile", profile, "--remote-debugging-port", "0"], {
  stdio: ["ignore", "pipe", "pipe"],
});

function address(child, pattern) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("startup timed out")), 12000);
    const read = data => {
      const match = String(data).match(pattern);
      if (match) { clearTimeout(timer); resolve(match[1]); }
    };
    child.stdout.on("data", read);
    child.stderr.on("data", read);
    child.once("error", reject);
  });
}

(async () => {
  const [http, bidi] = await Promise.all([
    address(mori, /(http:\/\/127\.0\.0\.1:\d+)/),
    address(firefox, /WebDriver BiDi listening on (ws:\/\/[^\s]+)/),
  ]);
  const socket = new WebSocket(bidi + "/session");
  let id = 0;
  const pending = new Map();
  socket.addEventListener("message", event => {
    const msg = JSON.parse(event.data);
    const request = pending.get(msg.id);
    if (request) {
      pending.delete(msg.id);
      msg.type === "error" ? request.reject(new Error(JSON.stringify(msg))) : request.resolve(msg.result);
    }
  });
  await new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve, {once: true});
    socket.addEventListener("error", reject, {once: true});
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const key = ++id;
    pending.set(key, {resolve, reject});
    setTimeout(() => { if (pending.delete(key)) reject(new Error(method + " timed out")); }, 10000).unref();
    socket.send(JSON.stringify({id: key, method, params}));
  });
  await send("session.new", {capabilities: {alwaysMatch: {}}});
  const context = (await send("browsingContext.getTree")).contexts[0].context;
  async function evaluate(expression) {
    const result = await send("script.evaluate", {expression, target: {context}, awaitPromise: false});
    if (result.type !== "success") throw new Error(JSON.stringify(result));
    return result.result.value;
  }
  function open(url) {
    return send("browsingContext.navigate", {context, url, wait: "complete"});
  }
  await open(http + "/manage");
  if (!(await evaluate('document.body.textContent.includes("아직 실행 기록이 없습니다")'))) {
    throw new Error("empty workspace does not show the empty state");
  }
  const run = JSON.parse(execFileSync(python, ["-B", "-m", "autolab", "demo", "--work-dir", work], {cwd: root}));
  // A probe of the same run: the top connection must link to its evidence.
  execFileSync(python, ["-B", "-m", "autolab", "mcp-probe", "--work-dir", work, "--run-id", run.run_id], {cwd: root});
  const measures = [];
  for (const width of [1440, 1024, 768, 390]) {
    await send("browsingContext.setViewport", {context, viewport: {width, height: width === 390 ? 844 : 950}});
    await open(http + "/manage");
    const data = JSON.parse(await evaluate(`JSON.stringify({width:innerWidth,
      pageOverflow:document.documentElement.scrollWidth>innerWidth,
      wide:[...document.querySelectorAll("main *")].filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(-4).map(e=>e.tagName+"."+e.className+":"+e.textContent.slice(0,50)),
      internal:(()=>{const c=document.body.cloneNode(true);c.querySelectorAll("code,style").forEach(e=>e.remove());
        return /\\b(MORI|ECO|RHUB|ASCI)\\b|I-Agent/.test(c.textContent)})(),
      nodeOverflow:[...document.querySelectorAll(".flow a")].filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.textContent.trim()),
      summaryBottom:Math.round(document.getElementById("latest").getBoundingClientRect().bottom),
      runLink:!!document.querySelector("#latest-run-audit"),
      probeLink:[...document.querySelectorAll("a.evidence")].some(a=>a.getAttribute("href")==="#mcp-probe"),
      resultsTab:[...document.querySelectorAll("header a")].some(a=>a.getAttribute("href")==="/"),
      recentLinks:[...document.querySelectorAll(".recent-runs a")].filter(a=>a.getBoundingClientRect().height>=44).length,
      labeledPinCells:[...document.querySelectorAll("td[data-label]")].length,
      architectureTop:Math.round(document.getElementById("architecture").getBoundingClientRect().top)
    })`));
    measures.push(data);
    if (width === 1440 || width === 390) {
      const image = await send("browsingContext.captureScreenshot", {context, origin: "viewport"});
      fs.writeFileSync(path.join(output, `${prefix}-${width}.png`), Buffer.from(image.data, "base64"));
    }
  }
  const inventory = JSON.parse(execFileSync(python, ["-B", "-m", "autolab", "inventory", "--work-dir", work], {cwd: root}));
  for (const width of [1440, 1024, 768, 390]) {
    await send("browsingContext.setViewport", {context, viewport: {width, height: width === 390 ? 844 : 950}});
    await open(http + "/manage/inventory");
    const data = JSON.parse(await evaluate(`JSON.stringify({page:"inventory",width:innerWidth,
      pageOverflow:document.documentElement.scrollWidth>innerWidth,
      wide:[...document.querySelectorAll("main *")].filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(-4).map(e=>e.tagName+"."+e.className+":"+e.textContent.slice(0,50)),
      internal:(()=>{const c=document.body.cloneNode(true);c.querySelectorAll("code,style").forEach(e=>e.remove());
        return /\\b(MORI|ECO|RHUB|ASCI)\\b|I-Agent/.test(c.textContent)})(),
      supportRows:document.querySelectorAll("#support tbody tr").length,
      toolCodes:[...document.querySelectorAll("td[data-label='도구'] code")].map(e=>e.textContent),
      unsupported:document.querySelectorAll("#support tbody td[data-label='상태'] .badge.bad").length,
      jumpLinks:[...document.querySelectorAll(".jump a")].map(a=>{const r=a.getBoundingClientRect();
        return {href:a.getAttribute("href"),height:Math.round(r.height),visible:r.bottom<=innerHeight&&r.right<=innerWidth}})
    })`));
    data.expectedSupport = inventory.support.items.length;
    data.expectedUnsupported = inventory.support.counts.unsupported || 0;
    data.expectedTools = inventory.mcp.servers.flatMap(s => s.tools.map(t => t.name));
    data.toolsMatch = JSON.stringify(data.toolCodes) === JSON.stringify(data.expectedTools);
    delete data.toolCodes; delete data.expectedTools;
    measures.push(data);
    if (width === 1440 || width === 390) {
      const image = await send("browsingContext.captureScreenshot", {context, origin: "viewport"});
      fs.writeFileSync(path.join(output, `${prefix}-inventory-${width}.png`), Buffer.from(image.data, "base64"));
    }
  }
  // The design-interface page ships only with its review data; a build without it omits the page.
  const interfaces = fs.existsSync(path.join(root, "autolab", "data", "interfaces.product.json"));
  for (const width of interfaces ? [1440, 1024, 768, 390] : []) {
    await send("browsingContext.setViewport", {context, viewport: {width, height: width === 390 ? 844 : 950}});
    await open(http + "/manage/interfaces");
    const data = JSON.parse(await evaluate(`JSON.stringify({page:"interfaces",width:innerWidth,
      pageOverflow:document.documentElement.scrollWidth>innerWidth,
      wide:[...document.querySelectorAll("main *")].filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(-4).map(e=>e.tagName+"."+e.className+":"+e.textContent.slice(0,50)),
      sections:document.querySelectorAll("main > section.panel[id^='I']").length,
      jump:[...document.querySelectorAll(".jump a")].filter(a=>a.getBoundingClientRect().height>=44).length,
      intact:document.body.textContent.includes("정본 해시 일치")
    })`));
    measures.push(data);
    if (width === 1440 || width === 390) {
      const image = await send("browsingContext.captureScreenshot", {context, origin: "viewport"});
      fs.writeFileSync(path.join(output, `${prefix}-interfaces-${width}.png`), Buffer.from(image.data, "base64"));
    }
  }
  // The public interface table: /manage/interfaces in a public build, /manage/contracts next to the review page.
  const contractsPath = interfaces ? "/manage/contracts" : "/manage/interfaces";
  const contracts = JSON.parse(execFileSync(python, ["-B", "-c",
    "import json,sys; from pathlib import Path; from autolab.contracts import interfaces; print(json.dumps(interfaces(Path(sys.argv[1]))))", work],
    {cwd: root}));
  for (const width of [1440, 1024, 768, 390]) {
    await send("browsingContext.setViewport", {context, viewport: {width, height: width === 390 ? 844 : 950}});
    await open(http + contractsPath);
    const data = JSON.parse(await evaluate(`JSON.stringify({page:"contracts",width:innerWidth,
      pageOverflow:document.documentElement.scrollWidth>innerWidth,
      wide:[...document.querySelectorAll("main *")].filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(-4).map(e=>e.tagName+"."+e.className+":"+e.textContent.slice(0,50)),
      internal:(()=>{const c=document.body.cloneNode(true);c.querySelectorAll("code,style").forEach(e=>e.remove());
        return /\\b(MORI|ECO|RHUB|ASCI)\\b|I-Agent/.test(c.textContent)})(),
      rows:[...document.querySelectorAll("table.contracts tbody tr")].map(r=>r.id),
      labeled:document.querySelectorAll("table.contracts td[data-label]").length,
      jump:[...document.querySelectorAll(".jump a")].filter(a=>a.getBoundingClientRect().height>=44).length
    })`));
    data.expectedRows = contracts.rows.map(r => r.id);
    measures.push(data);
    if (width === 1440 || width === 390) {
      const image = await send("browsingContext.captureScreenshot", {context, origin: "viewport"});
      fs.writeFileSync(path.join(output, `${prefix}-contracts-${width}.png`), Buffer.from(image.data, "base64"));
    }
  }
  // Keyboard: at 390 px, Tab through each public page; every focused link or summary must show a focus ring.
  const keyboard = [];
  async function key(value) {
    await send("input.performActions", {context, actions: [{type: "key", id: "keyboard",
      actions: [{type: "keyDown", value}, {type: "keyUp", value}]}]});
  }
  const TAB = "\uE004", ENTER = "\uE007";
  const focused = `JSON.stringify((()=>{const e=document.activeElement; if(!e||e===document.body) return null;
    const s=getComputedStyle(e); return {tag:e.tagName, href:e.getAttribute("href"), cls:e.className, fv:e.matches(":focus-visible"), os:s.outlineStyle, ow:s.outlineWidth, doc:document.hasFocus(),
    computed:s.outlineStyle!=="none" && parseFloat(s.outlineWidth)>=2,
    rule:[...document.styleSheets].flatMap(sheet=>[...sheet.cssRules]).some(r=>r.selectorText && r.style
      && r.style.outlineStyle && r.style.outlineStyle!=="none" && parseFloat(r.style.outlineWidth)>=2
      && r.selectorText.split(",").some(sel=>/:focus/.test(sel) && e.matches(sel.replace(/:focus(-visible)?/g,"").trim()||"*")))}})())`;
  await send("browsingContext.setViewport", {context, viewport: {width: 390, height: 844}});
  for (const page of ["/manage/inventory", "/manage", contractsPath, "/", "/manage"]) {
    await open(http + page);
    await send("browsingContext.activate", {context});
    const stops = [];
    for (let i = 0; i < 40; i++) {
      await key(TAB);
      const item = JSON.parse(await evaluate(focused));
      // With system focus the computed ring is measured; headless Firefox often leaves the document
      // without it (document.hasFocus() false), where :focus never applies: then a focus rule that
      // sets the outline on this element must exist.
      if (item) stops.push({...item, ring: item.doc ? item.computed : item.rule, measured: item.doc ? "computed" : "rule"});
    }
    keyboard.push({page, stops: stops.length, unringed: stops.filter(x => !x.ring),
      measuredComputed: stops.filter(x => x.measured === "computed").length,
      measuredRule: stops.filter(x => x.measured === "rule").length,
      nav: stops.filter(x => ["/manage", "/manage/inventory"].includes(x.href)).length,
      records: stops.filter(x => (x.href || "").startsWith("/record?run=")).length,
      jumps: stops.filter(x => (x.href || "").startsWith("#")).length});
  }
  // Enter on a record link opens that run's record.
  await open(http + "/manage");
  await send("browsingContext.activate", {context});
  let entered = null;
  for (let i = 0; i < 40 && !entered; i++) {
    await key(TAB);
    const item = JSON.parse(await evaluate(focused));
    if (item && item.cls === "record-link") {
      await key(ENTER);
      for (let j = 0; j < 50; j++) {
        await new Promise(resolve => setTimeout(resolve, 100));
        const where = await evaluate("location.pathname + location.search");
        if (where.startsWith("/record?run=")) { entered = where; break; }
      }
      entered = entered || "not navigated";
    }
  }
  keyboard.push({page: "enter", entered});
  measures.push({page: "keyboard", width: 390, keyboard});
  fs.writeFileSync(path.join(output, prefix + ".json"), JSON.stringify(measures, null, 2) + "\n");
  console.log(JSON.stringify(measures));
  if (process.argv.includes("--assert")) {
    const faces = measures.filter(m => m.page === "interfaces");
    if (faces.length !== (interfaces ? 4 : 0) || faces.some(m => m.pageOverflow || m.sections !== 11 || m.jump !== 11 || !m.intact)) {
      throw new Error("interfaces page layout or content regression");
    }
    const walk = measures.find(m => m.page === "keyboard").keyboard;
    const pagesWalked = walk.filter(w => w.page !== "enter");
    const at = name => walk.find(w => w.page === name);
    if (pagesWalked.some(w => w.stops < 3 || w.unringed.length) || at("/manage").nav < 1 || at("/manage").records < 1
        || at("/manage/inventory").jumps < 3 || at(contractsPath).jumps < 3 || at("/").records < 1
        || !(at("enter").entered || "").startsWith("/record?run=")) {
      throw new Error("keyboard focus or navigation regression: " + JSON.stringify(walk));
    }
    const tables = measures.filter(m => m.page === "contracts");
    if (tables.length !== 4 || tables.some(m => m.pageOverflow || m.internal || m.jump !== m.expectedRows.length
        || JSON.stringify(m.rows) !== JSON.stringify(m.expectedRows) || m.labeled !== 7 * m.expectedRows.length)) {
      throw new Error("public interface page layout or content regression");
    }
    // The internal review build lists internal support rows on the inventory page; a public build must not.
    if (measures.some(m => m.page !== "interfaces" && m.page !== "keyboard" && !(interfaces && m.page === "inventory") && m.internal)) {
      throw new Error("internal names in public page text");
    }
    const pages = measures.filter(m => m.page === "inventory");
    const jumpOk = m => ["#code", "#mcp", "#support"].every(h => m.jumpLinks.some(l => l.href === h && l.height >= 44 && l.visible));
    if (pages.length !== 4 || pages.some(m => !jumpOk(m) || m.pageOverflow || !m.toolsMatch || m.supportRows !== m.expectedSupport || m.unsupported !== m.expectedUnsupported)) {
      throw new Error("inventory page layout or content regression");
    }
    if (measures.filter(m => !m.page).some(m => m.pageOverflow || m.nodeOverflow.length || !m.runLink || !m.probeLink || !m.labeledPinCells || m.resultsTab || m.recentLinks < 1)) {
      throw new Error("dashboard layout or navigation regression");
    }
    if (measures.filter(m => !m.page).some(m => m.width <= 768 && m.summaryBottom >= m.architectureTop)) {
      throw new Error("mobile architecture obscures the run summary");
    }
    await open(http + "/manage");
    const record = await evaluate('document.getElementById("latest-run-audit").href');
    if (record !== http + "/record?run=" + run.run_id) throw new Error("audit link target");
    await open(record);
    if (!(await evaluate('document.body.textContent.includes("무결성 확인")'))) throw new Error("audit link result");
  }
  await send("session.end");
  socket.close();
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(() => {
  mori.kill("SIGTERM");
  firefox.kill("SIGTERM");
  firefox.once("close", () => fs.rmSync(temp, {recursive: true, force: true}));
});
