"use strict";
/* DeskPilot island: shows events from Python, sends commands back. No policy logic here.
   Every piece of event text goes in through textContent; nothing from an event is evaluated. */
const $ = (s, r = document) => r.querySelector(s);
const island = $("#island");
const history = $("#history");
const input = $("#text-in");

const SIZES = {
  idle:     { w: 126, h: 36, r: 18, tone: "" },
  thinking: { w: 312, h: 48, r: 24, tone: "think" },
  error:    { w: 348, h: 52, r: 26, tone: "err" },
  chat:     { w: () => Math.min(468, innerWidth - 24), h: () => Math.min(600, innerHeight - 40), r: 30, tone: "chat" },
};
const OUTCOME_RU = { completed: "выполнено", partial: "частично", failed: "не удалось", unverified: "не проверено" };

let state = "idle";
let running = false;
let approval = null; // { id, card } while the user is asked
let epoch = 0;       // bumped on "new dialog" to cancel running text streams

const api = () => (window.pywebview && window.pywebview.api) || null;
const callApi = (name, ...args) => { const a = api(); return a ? a[name](...args).catch(() => "") : Promise.resolve(""); };
const send = command => callApi("send", command);

/* ---------- island geometry -> Python (click-through region) ---------- */
let lastSent = 0, pending = 0;
function reportBox() {
  pending = 0; lastSent = performance.now();
  const b = island.getBoundingClientRect();
  const r = parseFloat(getComputedStyle(island).borderTopLeftRadius) || 0;
  callApi("report_box", b.left, b.top, b.width, b.height, Math.min(r, b.width / 2, b.height / 2), state);
}
function scheduleBox() { // at most ~60 per second, always ends with the final box
  if (pending) return;
  pending = setTimeout(reportBox, Math.max(0, 16 - (performance.now() - lastSent)));
}
new ResizeObserver(scheduleBox).observe(island);
island.addEventListener("transitionend", scheduleBox);

function setState(name, tone) {
  state = name;
  const z = SIZES[name];
  const w = typeof z.w === "function" ? z.w() : z.w;
  const h = typeof z.h === "function" ? z.h() : z.h;
  island.style.setProperty("--w", w + "px");
  island.style.setProperty("--h", h + "px");
  island.style.setProperty("--r", z.r + "px");
  if (name === "chat") { island.style.setProperty("--chat-w", w + "px"); island.style.setProperty("--chat-h", h + "px"); }
  island.dataset.state = name;
  island.dataset.tone = tone ?? z.tone;
  document.querySelectorAll(".view").forEach(v => v.classList.toggle("on", v.dataset.view === name));
  scheduleBox();
}
addEventListener("resize", () => { if (state === "chat") setState("chat", island.dataset.tone); });

function setSub(text, color) {
  const sub = $("#ch-sub");
  sub.textContent = "";
  const dot = document.createElement("i");
  dot.style.background = color || "var(--ok)";
  sub.append(dot, text);
}
function setRunning(on) {
  running = on;
  $("#ch-stop").hidden = !on;
  input.placeholder = on ? "Агент работает…" : "Напишите, что сделать";
}
function openChat(userInitiated) {
  setState("chat", approval ? "warn" : undefined);
  if (userInitiated) callApi("activate").then(() => setTimeout(() => input.focus(), 60));
}
function collapse() {
  if (approval) return; // the question stays visible until answered
  setState(running ? "thinking" : "idle");
}

/* ---------- chat content (text only) ---------- */
const scrollDown = (smooth = true) => history.scrollTo({ top: history.scrollHeight, behavior: smooth ? "smooth" : "auto" });
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function addUser(text) {
  const m = el("div", "msg user pop", text); history.appendChild(m); scrollDown(); return m;
}
function agentShell() {
  const wrap = el("div", "agent-wrap fade-in");
  const who = el("div", "who"); who.append(el("div", "orb"), "DeskPilot");
  const m = el("div", "msg agent"); wrap.append(who, m); history.appendChild(wrap);
  return m;
}
async function stream(text, my) { // typewriter, as in the prototype
  const m = agentShell(); const cur = el("span", "cur"); m.appendChild(cur);
  const node = document.createTextNode(""); m.insertBefore(node, cur);
  for (let i = 0; i < text.length; ) {
    if (my !== epoch) break;
    const k = 1 + Math.floor(Math.random() * 3);
    node.textContent += text.slice(i, i + k); i += k;
    if (history.scrollHeight - history.scrollTop - history.clientHeight < 80) scrollDown(false);
    await new Promise(r => setTimeout(r, 14 + Math.random() * 18));
  }
  node.textContent = text; cur.remove();
}
function addPage(url) {
  const c = el("div", "page-card fade-in");
  const body = el("div"); body.append(el("div", "pt", "Страница оставлена открытой"), el("div", "pu", url));
  const badge = el("div", "badge"); badge.append(el("i"), "открыта");
  c.append(el("div", "fav", "S"), body, badge);
  history.appendChild(c); scrollDown();
}

/* ---------- thinking pill ---------- */
function setThinking(label, tool) {
  $("#th-text").textContent = label;
  const chip = $("#th-chip");
  const shown = (tool || "").slice(0, 28);
  const old = chip.querySelector("span:not(.out)");
  if (old && old.textContent === shown) return;
  const s = el("span", "in", shown); chip.appendChild(s);
  requestAnimationFrame(() => requestAnimationFrame(() => { s.className = ""; if (old) old.className = "out"; }));
  setTimeout(() => old && old.remove(), 500);
}
function progressLabel(p) {
  switch (p.status) {
    case "thinking": return "Думаю…";
    case "started": return "Выполняю: " + p.tool;
    case "ok": return "Готово: " + p.tool;
    case "error": return "Ошибка: " + p.tool;
    case "denied": return "Отклонено политикой";
    default: return "Работаю";
  }
}

/* ---------- approval card ---------- */
function showApproval(a) {
  openChat(false);
  island.dataset.tone = "warn"; setSub("ждёт подтверждения", "var(--warn)");
  const card = el("div", "approve");
  const head = el("div", "ap-head"); head.append(el("div", "ic", "!"), "Нужно подтверждение", el("span", "risk", "действие"));
  const rows = el("div", "ap-rows");
  rows.append(el("span", "", "Действие"), el("span"), el("span", "", "Что"), el("span", "", a.summary));
  rows.children[1].appendChild(el("code", "", a.tool));
  const timer = el("div", "ap-timer"); const bar = el("i");
  const left = Math.max(1, (Date.parse(a.expires_at) - Date.now()) / 1000);
  if (isFinite(left)) bar.style.setProperty("--ap-s", Math.min(left, 3600) + "s");
  timer.appendChild(bar);
  const btns = el("div", "ap-btns");
  const deny = el("button", "deny", "Отклонить"), allow = el("button", "allow", "Подтвердить");
  btns.append(deny, allow);
  card.append(head, rows, timer, btns);
  history.appendChild(card); scrollDown();
  approval = { id: a.approval_id, card };
  // Approvals leave only through an explicit click on this card's own buttons.
  allow.onclick = e => { if (e.isTrusted && approval && approval.id === a.approval_id) send({ type: "approve", approval_id: a.approval_id }); };
  deny.onclick = e => { if (e.isTrusted && approval && approval.id === a.approval_id) send({ type: "deny", approval_id: a.approval_id }); };
}
function resolveApproval(d) {
  if (!approval || approval.id !== d.approval_id) return;
  const { card } = approval; approval = null;
  const ok = d.approved;
  card.className = "approve";
  card.style.borderColor = ok ? "rgba(var(--ok-rgb),.35)" : "var(--line)";
  card.style.background = ok ? "rgba(var(--ok-rgb),.06)" : "var(--s1)";
  const done = el("div", "ap-done"); const ic = el("div", "ic", ok ? "✓" : "×");
  ic.style.background = ok ? "rgba(var(--ok-rgb),.16)" : "var(--s3)";
  ic.style.color = ok ? "var(--ok)" : "var(--muted)";
  done.append(ic, ok ? "Разрешено" : d.reason === "user" ? "Отклонено" : "Отклонено (время вышло или остановлено)");
  card.replaceChildren(done);
  setSub(running ? "работает…" : "готов", running ? "var(--accent)" : undefined);
  if (running) setState("thinking");
}

/* ---------- events from Python ---------- */
const handlers = {
  ready(e) { setSub(e.mode === "mock" ? "готов · mock" : "готов"); if (!running) setState("idle"); },
  run_started(e) {
    setRunning(true); addUser(e.goal); setSub("думает…", "var(--accent)");
    setThinking("Думаю…", ""); setState("thinking");
  },
  progress(e) { setThinking(progressLabel(e), e.tool); },
  approval_request: showApproval,
  approval_resolved: resolveApproval,
  outcome(e) {
    setRunning(false); approval = null;
    openChat(false); setSub("готов");
    const my = epoch;
    stream(e.report, my).then(() => {
      if (my !== epoch) return;
      const bits = [OUTCOME_RU[e.outcome] || e.outcome, e.steps + " шаг."];
      history.appendChild(el("div", "meta", bits.join(" · ")));
      e.kept_urls.forEach(addPage);
      scrollDown();
    });
  },
  error(e) {
    setRunning(false); approval = null;
    $("#err-text").textContent = e.message; setState("error");
  },
};
window.deskpilot = {
  onEvent(evt) { const h = evt && Object.hasOwn(handlers, evt.type) ? handlers[evt.type] : null; if (h) h(evt); },
  openChat,
};

/* ---------- user input ---------- */
input.addEventListener("keydown", e => {
  if (e.key !== "Enter" || e.isComposing) return;
  const text = input.value.trim();
  if (!text || running) return;
  send({ type: "submit_goal", text }).then(err => { if (err) setSub("ошибка команды", "var(--err)"); });
  input.value = "";
});
$("#collapse").onclick = collapse;
$("#open-settings").onclick = e => { if (e.isTrusted) send({ type: "open_settings" }); };
$("#err-close").onclick = () => setState("idle");
$("#th-stop").onclick = $("#ch-stop").onclick = () => send({ type: "stop" });
$("#new-session").onclick = () => {
  epoch++; history.replaceChildren(); approval = null;
  send({ type: "new_session" });
};
island.addEventListener("click", () => { if (state === "idle") openChat(true); });
addEventListener("keydown", e => { if (e.key === "Escape") collapse(); });

setState("idle");
const ready = () => { callApi("page_ready"); scheduleBox(); };
if (api()) ready(); else addEventListener("pywebviewready", ready, { once: true });
