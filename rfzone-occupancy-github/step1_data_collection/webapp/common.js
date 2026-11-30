/* shared helpers: theme, header, tooltip, SVG line/bar charts, heat map. Labels go in via textContent (untrusted data). */
const $ = id => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs = {}, parent) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.append(e); return e; };
const h = (tag, attrs = {}, text) => { const e = document.createElement(tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (text != null) e.textContent = text; return e; };

/* theme */
function applyTheme(t) { if (t) document.documentElement.setAttribute("data-theme", t); else document.documentElement.removeAttribute("data-theme"); }
try { applyTheme(localStorage.getItem("rz-theme")); } catch (e) {}
function toggleTheme() {
  const dark = (document.documentElement.getAttribute("data-theme") || (matchMedia("(prefers-color-scheme:dark)").matches ? "dark" : "light")) === "dark";
  const t = dark ? "light" : "dark"; applyTheme(t); try { localStorage.setItem("rz-theme", t); } catch (e) {}
  window.dispatchEvent(new Event("rz-redraw"));
}

/* header shared by both pages */
function header(active) {
  const hd = h("header", { class: "top" });
  hd.innerHTML = `<div class="in"><div class="brand"><svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round">
    <path d="M6 20a14 14 0 0 1 20 0" style="stroke:var(--c1)"/><path d="M10 23.5a8.5 8.5 0 0 1 12 0" style="stroke:var(--c1)"/><circle cx="16" cy="27" r="1.6" fill="currentColor" style="stroke:none;fill:var(--c2)"/>
    <path d="M16 4v8" style="stroke:var(--c2)"/></svg><div>RF-Zone<small>Wi-Fi occupancy sensing</small></div></div>
    <nav class="tabs"><a href="/training" class="${active === 1 ? "on" : ""}">Training</a><a href="/testing" class="${active === 2 ? "on" : ""}">Testing</a></nav>
    <div class="sp"></div><span class="pill" id="conn"><span class="dot"></span><span>connecting…</span></span>
    ${active === 1 ? `    <span class="rsw"><button class="icon-btn" id="rstBtn" title="Reset / restart" aria-label="Reset or restart"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.6-5.9"/><path d="M20 4v5h-5"/></svg></button>
    <div class="rmenu" id="rstMenu" hidden><button id="rstS">Reset sensors<small>reboot the ESP32 boards, clear live history</small></button><button id="rstA">Restart system<small>restart the whole program (about 15 s)</small></button><div class="mut" id="rstMsg"></div></div></span>` : ""}
    <button class="icon-btn" id="themeBtn" title="Light / dark" aria-label="Toggle theme"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="8.5"/><path d="M12 3.5v17a8.5 8.5 0 0 0 0-17z" fill="currentColor"/></svg></button></div>`;
  document.body.prepend(hd);
  $("themeBtn").onclick = toggleTheme;
  if (!$("rstBtn")) return;                          // the reset menu exists on the Training page only
  $("rstBtn").onclick = e => { e.stopPropagation(); $("rstMenu").hidden = !$("rstMenu").hidden; };
  document.addEventListener("click", e => { if (!e.target.closest(".rsw")) $("rstMenu").hidden = true; });
  const go = async mode => {
    $("rstMsg").textContent = mode === "system" ? "Restarting…" : "Resetting sensors…";
    try {
      const r = await (await fetch("/api/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }) })).json();
      if (!r.ok) { $("rstMsg").textContent = r.error; return; }
    } catch (e) { $("rstMsg").textContent = "Restarting…"; }
    if (mode === "system") { for (let i = 0; i < 60; i++) { await new Promise(x => setTimeout(x, 1500)); try { await fetch("/api/state"); location.reload(); return; } catch (e) {} } }
    else { $("rstMsg").textContent = "Sensors rebooting: back in about 15 s."; setTimeout(() => { $("rstMenu").hidden = true; $("rstMsg").textContent = ""; }, 4000); }
  };
  $("rstS").onclick = () => go("sensors"); $("rstA").onclick = () => go("system");
}
function setConn(s) {
  const ok = s.nodes.length && s.nodes.every(n => n.connected);
  $("conn").innerHTML = ""; $("conn").append(h("span", { class: "dot" + (ok ? " ok" : "") }),
    h("span", {}, (s.demo ? "Demo · " : "") + s.nodes.filter(n => n.connected).length + "/" + s.n + " sensors online"));
}

/* tooltip */
let TT; function tip(show, x, y, head, rows) {
  if (!TT) { TT = h("div", { id: "tt" }); document.body.append(TT); }
  if (!show) { TT.style.display = "none"; return; }
  TT.replaceChildren(); if (head) TT.append(h("div", { class: "h" }, head));
  rows.forEach(r => { const d = h("div", { class: "r" }); const l = h("span"); if (r.color) l.append(h("i", { class: "k", style: "background:" + r.color }));
    l.append(document.createTextNode(r.name)); d.append(l, h("b", {}, r.value)); TT.append(d); });
  TT.style.display = "block"; const w = TT.offsetWidth, hh = TT.offsetHeight;
  TT.style.left = Math.min(x + 14, innerWidth - w - 8) + "px"; TT.style.top = Math.max(8, Math.min(y - hh - 10, innerHeight - hh - 8)) + "px";
}

function legend(root, series) {
  const d = h("div", { class: "legend" });
  series.forEach(s => { const sp = h("span"); sp.append(h("i", { style: "background:" + s.color }), document.createTextNode(s.name)); d.append(sp); });
  root.before(d); return d;
}

/* line chart: o = {labels, series:[{name,color,values}], yMin,yMax,fmt,shade:[bool],ref:{value,label},area,step,height} */
function lineChart(root, o) {
  root.classList.add("chart"); root.replaceChildren();
  const W = root.clientWidth || 600, H = o.height || 180, m = { l: 42, r: 10, t: 8, b: 22 }, n = o.labels.length;
  const vals = o.series.flatMap(s => s.values).filter(v => v != null && !isNaN(v));
  let lo = o.yMin ?? (vals.length ? Math.min(...vals) : 0), hi = o.yMax ?? (vals.length ? Math.max(...vals) : 1);
  if (o.yMin == null && o.yMax == null) { const p = (hi - lo || 1) * .1; lo -= p; hi += p; } else if (hi === lo) hi = lo + 1;
  const X = i => m.l + (n < 2 ? 0 : i / (n - 1)) * (W - m.l - m.r), Y = v => H - m.b - (v - lo) / (hi - lo) * (H - m.t - m.b);
  const fmt = o.fmt || (v => (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1)));
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": o.title || "chart" }, root);
  for (let i = 0; i <= 4; i++) { const v = lo + (hi - lo) * i / 4, y = Y(v);
    svgEl("line", { x1: m.l, x2: W - m.r, y1: y, y2: y, style: "stroke:var(--grid);stroke-width:1" }, svg);
    svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end" }, svg).textContent = fmt(v); }
  if (n) [0, Math.floor((n - 1) / 2), n - 1].forEach((i, k) => svgEl("text", { x: X(i), y: H - 5, "text-anchor": k === 0 ? "start" : k === 2 ? "end" : "middle" }, svg).textContent = o.labels[i] || "");
  if (o.shade) o.shade.forEach((on, i) => { if (on) svgEl("rect", { x: X(i) - (W - m.l - m.r) / Math.max(n - 1, 1) / 2, y: m.t, width: (W - m.l - m.r) / Math.max(n - 1, 1), height: H - m.t - m.b, style: "fill:var(--bad);opacity:.10" }, svg); });
  if (o.ref) { const y = Y(o.ref.value); svgEl("line", { x1: m.l, x2: W - m.r, y1: y, y2: y, style: "stroke:var(--tx3);stroke-dasharray:4 4" }, svg);
    svgEl("text", { x: W - m.r - 2, y: y - 4, "text-anchor": "end" }, svg).textContent = o.ref.label; }
  o.series.forEach(s => {
    let d = "", pen = false, last = null;
    s.values.forEach((v, i) => { if (v == null || isNaN(v)) { pen = false; return; }
      if (o.step && pen) d += `L${X(i)},${Y(last)}`; d += (pen ? "L" : "M") + X(i) + "," + Y(v); pen = true; last = v; });
    if (o.area && d) svgEl("path", { d: d + `L${X(n - 1)},${Y(lo)}L${X(0)},${Y(lo)}Z`, style: `fill:${s.color};opacity:.14` }, svg);
    svgEl("path", { d, style: `fill:none;stroke:${s.color};stroke-width:2;stroke-linejoin:round;stroke-linecap:round` }, svg);
  });
  const cross = svgEl("line", { y1: m.t, y2: H - m.b, style: "stroke:var(--tx3);stroke-width:1;display:none" }, svg);
  const dots = o.series.map(s => svgEl("circle", { r: 4, style: `fill:${s.color};stroke:var(--s1);stroke-width:2;display:none` }, svg));
  const hit = svgEl("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, style: "fill:transparent;cursor:crosshair" }, svg);
  hit.addEventListener("pointermove", e => {
    if (!n) return; const r = hit.getBoundingClientRect(), i = Math.max(0, Math.min(n - 1, Math.round((e.clientX - r.left) / r.width * (n - 1))));
    cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i)); cross.style.display = "";
    o.series.forEach((s, k) => { const v = s.values[i]; dots[k].style.display = v == null ? "none" : ""; if (v != null) { dots[k].setAttribute("cx", X(i)); dots[k].setAttribute("cy", Y(v)); } });
    tip(true, e.clientX, e.clientY, o.labels[i], o.series.map(s => ({ name: s.name, color: s.color, value: s.values[i] == null ? "–" : (o.tipFmt || fmt)(s.values[i]) })));
  });
  hit.addEventListener("pointerleave", () => { cross.style.display = "none"; dots.forEach(d => d.style.display = "none"); tip(false); });
}

/* grouped vertical bars: o = {cats, series:[{name,color,values,err}], fmt, height, yMin} */
function barChart(root, o) {
  root.classList.add("chart"); root.replaceChildren();
  const W = root.clientWidth || 600, H = o.height || 200, m = { l: 44, r: 10, t: 12, b: 28 }, nc = o.cats.length, ns = o.series.length;
  const all = o.series.flatMap(s => s.values.map((v, i) => v + ((s.err && s.err[i]) || 0))).filter(v => !isNaN(v));
  const lo = Math.min(0, o.yMin ?? 0), hi = (all.length ? Math.max(...all) : 1) * 1.1 || 1;
  const Y = v => H - m.b - (v - lo) / (hi - lo) * (H - m.t - m.b), gw = (W - m.l - m.r) / Math.max(nc, 1);
  const fmt = o.fmt || (v => v.toFixed(1)), svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": o.title || "bar chart" }, root);
  for (let i = 0; i <= 4; i++) { const v = lo + (hi - lo) * i / 4, y = Y(v);
    svgEl("line", { x1: m.l, x2: W - m.r, y1: y, y2: y, style: "stroke:var(--grid)" }, svg); svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end" }, svg).textContent = fmt(v); }
  const bw = Math.min(46, (gw * .72 - (ns - 1) * 2) / ns);
  o.cats.forEach((c, ci) => {
    const gx = m.l + gw * ci + (gw - (bw * ns + (ns - 1) * 2)) / 2;
    svgEl("text", { x: m.l + gw * ci + gw / 2, y: H - 9, "text-anchor": "middle" }, svg).textContent = c.length > 14 ? c.slice(0, 13) + "…" : c;
    o.series.forEach((s, si) => {
      const v = s.values[ci]; if (v == null || isNaN(v)) return; const x = gx + si * (bw + 2), y = Y(v), hh = Math.max(1, Y(lo) - y), r = Math.min(4, bw / 2, hh);
      const bar = svgEl("path", { d: `M${x},${Y(lo)}V${y + r}Q${x},${y} ${x + r},${y}H${x + bw - r}Q${x + bw},${y} ${x + bw},${y + r}V${Y(lo)}Z`, style: `fill:${s.color}` }, svg);
      if (s.err && s.err[ci]) { const cx = x + bw / 2; svgEl("path", { d: `M${cx},${Y(v - s.err[ci] > lo ? v - s.err[ci] : lo)}V${Y(v + s.err[ci])}`, style: "stroke:var(--tx2);stroke-width:1.5;opacity:.6" }, svg); }
      const hit = svgEl("rect", { x: x - 2, y: m.t, width: bw + 4, height: H - m.t - m.b, style: "fill:transparent" }, svg);
      hit.addEventListener("pointermove", e => { bar.style.opacity = .8; tip(true, e.clientX, e.clientY, c, [{ name: s.name, color: s.color, value: fmt(v) + (s.err ? " ± " + fmt(s.err[ci] || 0) : "") }]); });
      hit.addEventListener("pointerleave", () => { bar.style.opacity = 1; tip(false); });
    });
  });
}

/* heat map: matrix[r][c], sequential one-hue ramp, hover shows the cell */
function heat(root, rows, cols, M, rowName = "true", colName = "predicted") {
  root.replaceChildren(); root.className = "heat"; root.style.gridTemplateColumns = `90px repeat(${cols.length},1fr)`;
  const mx = Math.max(1, ...M.flat()); root.append(h("div", { class: "hd" }));
  cols.forEach(c => root.append(h("div", { class: "hd" }, c)));
  rows.forEach((r, i) => { root.append(h("div", { class: "hd", style: "justify-content:end;text-align:right" }, r));
    cols.forEach((c, j) => { const t = M[i][j] / mx, d = h("div", {}, M[i][j]);
      d.style.background = `color-mix(in srgb,var(--seq-hi) ${Math.round(t * 100)}%,var(--seq-lo) ${100 - Math.round(t * 100)}%)`; d.style.color = t > .45 ? "#fff" : "var(--tx)";
      if (!document.documentElement.getAttribute("data-theme") && matchMedia("(prefers-color-scheme:dark)").matches || document.documentElement.getAttribute("data-theme") === "dark") d.style.color = t > .55 ? "#0b0b0b" : "var(--tx)";
      if (i === j) d.style.outline = "2px solid var(--tx3)"; d.style.outlineOffset = "-2px";
      d.addEventListener("pointermove", e => tip(true, e.clientX, e.clientY, `${rowName}: ${r}`, [{ name: `predicted ${c}`, value: M[i][j] + " rows" }]));
      d.addEventListener("pointerleave", () => tip(false)); root.append(d); }); });
}
const personSVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="3.6"/><path d="M4.5 20.5c.8-4 3.7-6 7.5-6s6.7 2 7.5 6"/></svg>';
const checkSVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M8 12.5l3 3 5-6"/></svg>';

/* capture health of one sensor: node.link comes from the server (strict parser + sequence numbers) */
function wdNote(d,n){const W=n.watchdog;
  if(W&&W.state==="attention")d.append(h("div",{style:"color:#d13b2f;font-weight:600;margin-top:4px"},"⚠ Needs attention: resets do not help. Check the USB cable and port, and the Wi-Fi signal."));
  else if(W&&W.resets)d.append(h("div",{style:"margin-top:4px"},"Auto-reset "+W.resets+"× (last "+W.last+")"))}
function linkLine(n){
  const L=n.link,d=h("div",{class:"note",style:"margin-top:6px"});
  if(!L||!L.frames&&!L.bad){d.textContent="link: waiting for data frames";wdNote(d,n);return d}
  const bad=L.bad30>0||L.loss30>10,parts=[
    L.ch?"channel "+L.ch:null,L.dt_ms?"frame every "+L.dt_ms+" ms":null,
    "lost "+L.loss30+" % (30 s)",L.bad30+" corrupt lines (30 s)",
    L.resets?L.resets+" board reset"+(L.resets>1?"s":""):null].filter(Boolean);
  d.textContent=(bad?"⚠ ":"✓ ")+parts.join(" · ");
  wdNote(d,n);
  d.title="Since start: "+L.frames+" valid frames, "+L.lost+" lost (sequence gaps), "+L.bad+" rejected lines "+JSON.stringify(L.reasons)+", noise floor "+L.noise+" dBm";
  return d}

/* human-friendly label: "partially_occupied" -> "Partially occupied", "3_people" -> "3 people", "empty" -> "Empty" */
function pretty(l) {
  if (l == null || l === "") return "–";
  l = String(l);
  if (l === "empty" || l === "outside_empty") return "Empty";
  let m = l.match(/^(\d+)_(person|people)$/); if (m) return m[1] + (m[1] === "1" ? " person" : " people");
  m = l.match(/^(\d+)_(\d+)_people$/); if (m) return m[1] + "–" + m[2] + " people";
  l = l.replace(/_/g, " "); return l.charAt(0).toUpperCase() + l.slice(1);
}
/* head-count a class label stands for (empty -> 0, "3_people" -> 3), or null for zone names */
function countOf(l) { l = String(l); if (l === "empty") return 0; const m = l.match(/^(\d+)_(person|people)$/); return m ? +m[1] : null; }
/* ?theme=dark|light in the URL forces a theme (handy for sharing a screenshot) */
try { const t = new URLSearchParams(location.search).get("theme"); if (t === "dark" || t === "light") applyTheme(t); } catch (e) {}

/* ---- master / slave connection table (Training and Testing pages): elements cCount, cSum, cRows, cMsg ---- */
let cBusy=0;
function signal(r){if(r==null)return"–";return r+" dBm · "+(r>=-60?"strong":r>=-70?"good":r>=-80?"weak":"very weak")}
function connections(S){
  const want=S.slaves??2;                              // chosen on this page; extra boards that appear are listed too
  if(Date.now()-cBusy>3000&&document.activeElement!==$("cCount"))$("cCount").value=want;
  const total=Math.max(S.nodes.length,want+1),rows=[];let linked=0,master=null;
  for(let i=0;i<total;i++){
    const n=S.nodes[i],wl=n&&n.port.startsWith("relay"),on=!!(n&&n.connected),flow=on&&n.n>0;
    let name=i?"Node "+(i+1)+" · slave":"Node 1 · master",st,info,led=i?"two short flashes per second":"one short flash per second",good=false;
    if(wl||(i&&!n)){
      good=flow;if(flow&&i<=want)linked++;
      st=flow?"Connected through the master":on?"Linked, waiting for data":"Not connected";
      info=flow?n.status.replace(/^ok · /,"")+" · "+n.n+" packets/s"+(n.link?" · lost "+n.link.loss30+" %":""):"Power its adapter. Keep it near the master; it needs the same cluster sketch.";
    }else if(on){
      good=flow;if(i)name="Node "+(i+1)+" · USB board";
      if(!i)master=n;
      st=flow?"Connected by USB":"On USB, no data yet";
      info=n.role===undefined?"Restart the web server to check the sketch.":
        n.role==="master"?"Cluster sketch confirmed"+(n.ip?" · IP "+n.ip:""):
        (flow?"Master role not confirmed: upload cluster_csi_node.ino, otherwise slaves cannot connect.":n.status);
      if(i){info="A board on USB acts as a master. Move it to a power adapter to use it as a slave.";led="one short flash per second"}
    }else{st="Not connected";info=i?"Check its USB cable or power.":"Plug the master into the server computer with a USB data cable.";}
    const tr=h("tr"),c=h("td");c.append(h("span",{class:"dot"+(good?" ok":"")}),document.createTextNode(" "+st));
    if(i>want)name+=" (extra)";
    tr.append(h("td",{},name),c,h("td",{},signal(on?n.rssi:null)),h("td",{class:"tx2"},info),h("td",{class:"tx2"},led));rows.push(tr)}
  $("cRows").replaceChildren(...rows);
  $("cSum").textContent=S.demo?"Demo mode: simulated sensors":!master?"Master not connected":linked+" of "+want+" slaves connected to the master"}
function bindSlaveCount(){$("cCount").onchange=async e=>{cBusy=Date.now();$("cMsg").textContent="";
  try{const r=await (await fetch("/api/cluster/slaves",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({slaves:+e.target.value})})).json();
    $("cMsg").textContent=r.ok?"Saved.":r.error||"Not saved."}catch(x){$("cMsg").textContent="Not saved: the web server needs a restart."}
  e.target.blur()}}
