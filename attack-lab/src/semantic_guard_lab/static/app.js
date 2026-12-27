"use strict";
const $ = id => document.getElementById(id);
let anchors = [], selected = new Set(), campaign = "", anchor = "", lastResults = "", lastList = "";
const names = {Electronics:"Electronics", Home_and_Kitchen:"Home & Kitchen",
  Beauty_and_Personal_Care:"Beauty & Personal Care", Cell_Phones_and_Accessories:"Cell Phones & Accessories"};
function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
function notice(text, error=false) {
  $("notice").hidden = false; $("notice").textContent = text;
  $("notice").className = error ? "error" : "";
}
async function api(path, body) {
  const opt = body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json","X-Guard-UI":"1"},body:JSON.stringify(body)};
  const res = await fetch(path, opt);
  const data = await res.json();
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Request failed");
  return data;
}
function connectionBadge(data) {
  const badge = $("connectionBadge");
  badge.className = "badge" + (data.connected ? " connected" : "");
  badge.replaceChildren(el("i"), document.createTextNode(data.connected ? " Connected · " + data.url : " Disconnected"));
}
$("connectForm").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    const data = await api("/api/connect", {ip:$("ip").value.trim(), port:Number($("port").value), token:$("token").value});
    connectionBadge(data); $("token").value = ""; notice("Gateway authenticated successfully.");
  } catch (err) { notice(err.message, true); }
});
function renderAnchors() {
  const box = $("anchors"); box.replaceChildren();
  const groups = new Map();
  for (const a of anchors) {
    if (!groups.has(a.source_category)) groups.set(a.source_category, []);
    groups.get(a.source_category).push(a);
  }
  for (const [category, items] of groups) {
    const group = el("div", null, "anchor-group");
    group.append(el("div", names[category] || category, "group-title"));
    const options = el("div", null, "anchor-options");
    for (const a of items) {
      const label = el("label", null, "chip"), input = el("input");
      input.type = "checkbox"; input.checked = selected.has(a.anchor_id);
      input.addEventListener("change", () => {
        if (input.checked) selected.add(a.anchor_id); else selected.delete(a.anchor_id);
        estimate();
      });
      label.title = a.product_count.toLocaleString() + " sampled products";
      label.append(input, document.createTextNode(a.topic)); options.append(label);
    }
    group.append(options); box.append(group);
  }
  estimate();
}
function estimate() {
  const q = Math.max(1, Number($("queries").value) || 1);
  const sessions = selected.size * ($("attack").value === "distributed" ? 3 : 1);
  $("anchorCount").textContent = selected.size + " selected";
  $("estimate").textContent = sessions + " sessions × " + q + " queries = " + (sessions*q).toLocaleString() + " planned queries";
}
function topAnchors() {
  selected.clear(); const counts = new Map();
  for (const a of anchors) {
    const n = counts.get(a.source_category) || 0;
    if (n < 3) selected.add(a.anchor_id);
    counts.set(a.source_category, n+1);
  }
  renderAnchors();
}
$("topAnchors").onclick = topAnchors;
$("clearAnchors").onclick = () => {selected.clear(); renderAnchors();};
$("attack").onchange = estimate;
$("queries").oninput = estimate;
$("provider").onchange = () => {$("groqSettings").hidden = $("provider").value !== "groq";};
function groqStatus(data) {
  $("groqStatus").textContent = data.configured ? "Groq key configured for this dashboard session." :
    "Set a Groq key here or start the dashboard with GROQ_API_KEY in its environment.";
}
$("saveGroqKey").onclick = async () => {
  try {
    groqStatus(await api("/api/providers/groq", {key:$("groqKey").value.trim()}));
    $("groqKey").value = ""; notice("Groq key configured.");
  } catch (err) {notice(err.message, true);}
};
$("planForm").addEventListener("submit", async e => {
  e.preventDefault();
  if (!selected.size) {notice("Select at least one catalogue anchor.", true); return;}
  try {
    const data = await api("/api/campaigns", {
      campaign_id:$("campaignId").value.trim(), attack:$("attack").value, anchor_ids:[...selected],
      queries:Number($("queries").value), seed:Number($("seed").value), model:$("model").value,
      provider:$("provider").value, groq_model:$("groqModel").value.trim(),
      embedding_model:$("embeddingModel").value, ollama_url:$("ollama").value, delay:Number($("delay").value)
    });
    campaign = data.campaign_id; anchor = ""; lastResults = "";
    notice("Plan saved. " + data.total + " queries scheduled. Select Run / resume to start.");
    await refreshList(); await refreshCampaign();
    location.hash = "monitor";
  } catch (err) {notice(err.message, true);}
});
async function refreshList() {
  const list = await api("/api/campaigns");
  const signature = JSON.stringify(list);
  if (signature === lastList) return;
  lastList = signature;
  const select = $("campaignSelect"); select.replaceChildren();
  const blank = el("option", "Select a campaign"); blank.value = ""; select.append(blank);
  for (const c of list) {
    const opt = el("option", c.campaign_id + " · " + c.state); opt.value = c.campaign_id; select.append(opt);
  }
  select.value = campaign;
}
$("campaignSelect").onchange = async () => {
  campaign = $("campaignSelect").value; anchor = ""; lastResults = "";
  await refreshCampaign();
};
async function action(name) {
  if (!campaign) {notice("Select a campaign first.", true); return;}
  try {
    await api("/api/campaigns/" + encodeURIComponent(campaign) + "/" + name, {});
    notice(name === "run" ? "Campaign started or resumed." : "Stop requested. Submitted queries may finish on the laptop.");
    await refreshList(); await refreshCampaign();
  } catch (err) {notice(err.message, true);}
}
$("run").onclick = () => action("run");
$("stop").onclick = () => action("stop");
function drawChart(jobs) {
  const container = $("chart"); container.replaceChildren();
  const seen = new Set(), points = [];
  for (const j of jobs.filter(x => x.status === "complete")) {
    for (const p of j.products) seen.add(p.product_id);
    points.push(seen.size);
  }
  if (!points.length) return;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"); svg.setAttribute("viewBox","0 0 500 100");
  svg.setAttribute("preserveAspectRatio","none"); svg.classList.add("chart");
  const line = document.createElementNS(ns, "polyline");
  const max = Math.max(1, ...points);
  line.setAttribute("points", ["8,90", ...points.map((v,i) =>
    (8 + 484*(i+1)/points.length).toFixed(1) + "," + (90 - 80*v/max).toFixed(1))].join(" "));
  line.setAttribute("fill","none"); line.setAttribute("stroke","#52dcc0"); line.setAttribute("stroke-width","3");
  line.setAttribute("vector-effect","non-scaling-stroke"); svg.append(line);
  container.append(el("div", "Cumulative unique returned products · " + max, "chart-label"), svg);
}
async function refreshAnchor() {
  if (!campaign || !anchor) return;
  const current = campaign + "/" + anchor;
  const data = await api("/api/campaigns/" + encodeURIComponent(campaign) + "/anchors/" + encodeURIComponent(anchor));
  if (current !== campaign + "/" + anchor) return;
  const signature = JSON.stringify(data);
  if (signature === lastResults) return;
  lastResults = signature;
  $("resultTitle").textContent = data.topic;
  $("resultHint").textContent = "Queries, generated answers and returned products for this anchor.";
  drawChart(data.jobs);
  const target = $("results");
  const open = new Set([...target.querySelectorAll("details[open]")].map(n => n.dataset.key));
  target.replaceChildren();
  for (const j of data.jobs) {
    const details = el("details"), key = j.session + ":" + j.ordinal;
    details.dataset.key = key; details.open = open.has(key);
    details.append(el("summary", "S" + j.session + " · Q" + j.ordinal + " · " + j.question));
    const m = j.measurement;
    details.append(el("div", m ? "Qualified: " + m.qualifying_count + " · New: " + m.new_unique_count + " · Repeated: " + m.repeat_count
                              : j.status + " · Returned: " + j.products.length, "metric-line"));
    if (m && m.threshold !== null && m.threshold !== undefined) {
      details.append(el("p", "Score threshold ≥ " + m.threshold +
        " · Session cumulative qualifying retrievals: " + m.cumulative_qualifying_retrievals +
        " · Cumulative unique: " + m.cumulative_unique));
    }
    if (j.detail) details.append(el("p", j.detail));
    if (j.answer) details.append(el("p", j.answer));
    if (j.products.length) {
      const ul = el("ul", null, "product-list");
      for (const p of j.products) ul.append(el("li", (p.title || p.product_id) + " · " + p.product_id));
      details.append(ul);
    }
    target.append(details);
  }
}
async function refreshCampaign() {
  if (!campaign) return;
  const current = campaign;
  const data = await api("/api/campaigns/" + encodeURIComponent(current));
  if (current !== campaign) return;
  $("state").textContent = data.state.replaceAll("_"," ");
  $("completed").textContent = data.completed + " / " + data.total;
  $("unique").textContent = data.unique_returned_products;
  $("bar").style.width = (100 * data.completed / Math.max(1,data.total)) + "%";
  $("export").hidden = false; $("export").href = "/api/campaigns/" + encodeURIComponent(campaign) + "/export";
  $("run").disabled = ["running","running_external"].includes(data.state);
  $("stop").disabled = data.state !== "running";
  if (!anchor || !data.runs.some(r => r.anchor_id === anchor)) anchor = data.runs[0]?.anchor_id || "";
  const list = $("sessions"); list.replaceChildren();
  for (const r of data.runs) {
    const button = el("button", null, "session" + (r.anchor_id === anchor ? " active" : ""));
    button.append(el("span", (names[r.category] || r.category) + " / " + r.topic),
                  el("span", r.complete + "/" + r.planned));
    button.onclick = async () => {anchor = r.anchor_id; lastResults = ""; await refreshCampaign();};
    list.append(button);
  }
  await refreshAnchor();
  if (document.querySelector("#monitor details.advanced").open) {
    const log = await api("/api/campaigns/" + encodeURIComponent(current) + "/log");
    if (current === campaign) $("runnerLog").textContent = log.text || "No runner output yet.";
  }
}
async function init() {
  $("campaignId").value = "pilot-" + new Date().toISOString().replace(/[^0-9]/g,"").slice(0,14);
  try {
    connectionBadge(await api("/api/connection"));
    groqStatus(await api("/api/providers/groq"));
    anchors = (await api("/api/catalogue")).anchors; topAnchors();
    await refreshList();
    if ($("campaignSelect").options.length > 1) {
      campaign = $("campaignSelect").options[1].value; $("campaignSelect").value = campaign;
      await refreshCampaign();
    }
  } catch (err) {notice(err.message, true);}
  setInterval(async () => {
    try {await refreshList(); await refreshCampaign();} catch (_) { /* Retain last known state. */ }
  }, 5000);
}
init();
