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
let question = null; // { id, card } while the agent waits for an answer (never an approval)
let grantAsk = null; // { id, card } while a typed standing-permission phrase waits for the buttons
let lang = "ru";
const T = {
  ru: { ask: "Вопрос агента", ph: "Ваш ответ…", send: "Отправить ответ", waiting: "Жду ответа…", sub: "ждёт ответа",
        think: "Думаю…", sent: "Ответ отправлен", late: "Вопрос закрыт: время вышло", closed: "Вопрос закрыт",
        stop: "Остановить озвучивание", field: "Ответ на вопрос агента",
        captureBundle: "Разрешить полное управление и отправку снимков этой программы в OpenAI до конца запроса", clickOnly: "Разрешить кнопки и вкладки до конца запроса", clickHint: "Только кнопки и выбор обычных вкладок, а также инструменты Paint: ластик и карандаш в этом окне. Ссылки, ввод текста, клавиши, координаты не разрешены. Для каждого снимка экрана нужно отдельное согласие. Полный доступ можно запросить отдельно. Для важных действий спрошу отдельно.", clickSelected: "Выбрано. Подтвердите голосовым кодом.",
        always: "Разрешать всегда", rule: "Правило", gHead: "Постоянное разрешение", gSave: "Сохранить правило",
        gCancel: "Отмена", gNot: "Не сохранится", gRest: "Остальная часть запроса выполнится после вашего ответа.",
        gSaved: "Правило сохранено", gCancelled: "Правило не сохранено", gLate: "Предложение закрыто: время вышло",
        heard: "Услышано", vListen: "Слушаю: назовите код", vBusy: "Распознаю…", vWait: "Микрофон откроется сам",
        vHint: "Мышь и клавиатура заняты агентом: подтвердите голосом" },
  en: { ask: "Agent question", ph: "Your answer…", send: "Send answer", waiting: "Waiting for your answer…", sub: "waiting for an answer",
        think: "Thinking…", sent: "Answer sent", late: "Question closed: time ran out", closed: "Question closed",
        stop: "Stop speaking", field: "Answer to the agent's question",
        captureBundle: "Allow full control and sending screenshots of this program to OpenAI for this request", clickOnly: "Allow buttons and tabs for this request", clickHint: "Only buttons and selection of normal tabs in this window. The Paint eraser and pencil tools are also allowed. Links, text entry, keys and coordinates are not allowed. Each screenshot requires separate consent. Full control can be requested separately. Important actions require separate confirmation.", clickSelected: "Selected. Confirm with the voice code.",
        always: "Always allow", rule: "Rule", gHead: "Standing permission", gSave: "Save rule",
        gCancel: "Cancel", gNot: "Will not be saved", gRest: "The rest of your request runs after your answer.",
        gSaved: "Rule saved", gCancelled: "Rule not saved", gLate: "Offer closed: time ran out",
        heard: "Heard", vListen: "Listening: say the code", vBusy: "Recognizing…", vWait: "The microphone opens by itself",
        vHint: "The agent is using the mouse and keyboard: confirm by voice" },
};
const tr = k => (T[lang] || T.ru)[k];
const WAKE = {
  ru: { none: "Голос недоступен", off: "Фраза выкл", loading: "Загрузка…", waiting: "Жду «{p}»", listening: "Слушаю", error: "Ошибка микрофона", unavailable: "Недоступно",
        t_off: "Прослушивание фразы «{p}» выключено. Нажмите, чтобы включить: микрофон будет открыт, пока вы не выключите.",
        t_on: "Слушаю фразу «{p}». Нажмите, чтобы выключить и закрыть микрофон.", t_none: "Голосовой ввод не запущен" },
  en: { none: "Voice unavailable", off: "Phrase off", loading: "Loading…", waiting: "Waiting for “{p}”", listening: "Listening", error: "Microphone error", unavailable: "Unavailable",
        t_off: "Listening for “{p}” is off. Click to turn it on: the microphone stays open until you turn it off.",
        t_on: "Listening for “{p}”. Click to turn it off and close the microphone.", t_none: "Voice input is not running" },
};
let wake = null; // last wake_state event from Python
function renderWake() {
  const t = WAKE[lang] || WAKE.ru, btn = $("#wake-btn"), dot = $("#wake-dot");
  const st = wake ? wake.state : "none", p = wake && wake.phrase ? wake.phrase : "Джарвис";
  const label = (t[st] || t.none).replace("{p}", p);
  $("#wake-text").textContent = label;
  btn.dataset.wake = dot.dataset.wake = st;
  btn.disabled = !wake;
  btn.setAttribute("aria-pressed", String(!!(wake && wake.enabled)));
  const why = wake && wake.message ? " " + wake.message : "";
  btn.title = dot.title = !wake ? t.t_none : (st === "off" ? t.t_off : st === "error" || st === "unavailable" ? label + "." + why + " " + (wake.enabled ? t.t_on : t.t_off) : t.t_on).replace("{p}", p);
}
let epoch = 0;       // bumped on "new dialog" to cancel running text streams
const voice = { on: false, state: "idle", purpose: "goal" }; // mirrors the Python controller
const VOICE_PLACEHOLDER = { loading: "Загружаю голосовую модель…", listening: "Слушаю…", transcribing: "Распознаю…" };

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
function refreshInput() {
  const busy = voice.state !== "idle";
  input.readOnly = busy;
  input.placeholder = VOICE_PLACEHOLDER[voice.state] || (question ? tr("ph") : running ? "Агент работает…" : "Напишите, что сделать");
  document.querySelectorAll(".mic-btn, .ap-mic").forEach(b => { b.dataset.voice = voice.state; });
}
function setRunning(on) {
  running = on;
  $("#ch-stop").hidden = !on;
  refreshInput();
}
function openChat(userInitiated) {
  setState("chat", approval || grantAsk ? "warn" : question ? "ask" : undefined);
  requestAnimationFrame(() => scrollDown(false)); // a click on the pill shows the end of the history
  if (userInitiated) callApi("activate").then(() => setTimeout(() => input.focus(), 60));
}
function collapse() {
  const handsFree = approval && approval.voiceOnly; // Python owns that microphone
  if (voice.state !== "idle" && !handsFree) send({ type: "voice_cancel" }); // Esc / collapse stop listening
  if (approval || question || grantAsk) return; // an open request stays visible until answered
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
  const isVoice = a.channel === "voice", only = isVoice && a.voice_only === true; // hands-free: no button approves
  if (only) btns.append(deny);
  else if (isVoice) {
    const mic = el("button", "ap-mic", "🎤"); mic.title = "Ответить голосом"; mic.dataset.voice = voice.state;
    mic.disabled = !voice.on; mic.onclick = toggleMic;
    btns.append(deny, mic, allow);
  } else btns.append(deny, allow);
  card.append(head, rows);
  const codeEl = isVoice ? el("div", only ? "ap-code big" : "ap-code", a.prompt) : null;
  const listenEl = only ? el("div", "ap-listen") : null;
  if (listenEl) { listenEl.setAttribute("role", "status"); listenEl.setAttribute("aria-live", "polite"); }
  if (codeEl) card.append(codeEl);
  if (listenEl) card.append(listenEl, el("div", "ap-note", tr("vHint")));
  card.append(timer, btns);
  if (a.click_only_offer === true) {
    const button = el("button", "ap-click-only", tr("clickOnly")); button.type = "button";
    button.onclick = e => { if (e.isTrusted && approval && approval.id === a.approval_id && approval.card === card) send({ type: "select_click_only", approval_id: a.approval_id }); };
    const wrap = el("div", "ap-grant"); wrap.append(button, el("div", "ap-rule", tr("clickHint")));
    card.append(wrap);
    const bundle = el("button", "ap-capture-bundle", tr("captureBundle")); bundle.type = "button";
    bundle.onclick = e => { if (e.isTrusted && approval && approval.id === a.approval_id && approval.card === card) send({ type: "select_capture_bundle", approval_id: a.approval_id }); };
    card.append(bundle);
  }
  if (a.grant_offer && !isVoice) { // the rule is shown exactly as Python built it; the page never sends one
    const always = el("button", "ap-always", tr("always")); always.type = "button";
    always.setAttribute("aria-label", tr("always") + ": " + a.grant_offer);
    always.onclick = e => { if (e.isTrusted && approval && approval.id === a.approval_id) send({ type: "approve_always", approval_id: a.approval_id }); };
    const wrap = el("div", "ap-grant"); wrap.append(always, el("div", "ap-rule", tr("rule") + ": " + a.grant_offer));
    card.append(wrap);
  }
  history.appendChild(card); scrollDown();
  approval = { id: a.approval_id, card, voice: isVoice, voiceOnly: only, anchor: timer, timer, btns, allow, codeEl, listenEl };
  renderListen();
  // Approvals leave only through an explicit click on this card's own buttons.
  allow.onclick = e => { if (e.isTrusted && approval && approval.id === a.approval_id) send({ type: "approve", approval_id: a.approval_id }); };
  deny.onclick = e => { if (e.isTrusted && approval && approval.id === a.approval_id) send({ type: "deny", approval_id: a.approval_id }); };
}
function renderListen() { // the listening indicator of a hands-free card follows the microphone
  if (!approval || !approval.listenEl) return;
  const on = voice.state === "listening" && voice.purpose === "approval";
  approval.listenEl.dataset.on = on ? "1" : "0";
  approval.listenEl.textContent = on ? tr("vListen") : voice.state === "transcribing" ? tr("vBusy") : tr("vWait");
}
function restartTimer(a, expiresAt) {
  const bar = el("i"), left = Math.max(1, (Date.parse(expiresAt) - Date.now()) / 1000);
  if (isFinite(left)) bar.style.setProperty("--ap-s", Math.min(left, 3600) + "s");
  a.timer.replaceChildren(bar);
}
function resolveApproval(d) {
  if (!approval || approval.id !== d.approval_id) return;
  const { card, voiceOnly } = approval; approval = null;
  if (voice.state !== "idle" && voice.purpose === "approval" && !voiceOnly) send({ type: "voice_cancel" });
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

/* ---------- typed standing-permission phrase: grantAsk card (buttons only, never voice) ---------- */
function showConfirm(c) {
  openChat(false);
  island.dataset.tone = "warn"; setSub(tr("gHead"), "var(--warn)");
  const card = el("div", "approve grant"); card.setAttribute("role", "group"); card.setAttribute("aria-label", tr("gHead"));
  const head = el("div", "ap-head"); head.append(el("div", "ic", "!"), tr("gHead"));
  const list = el("ul", "gr-rules"); c.rules.forEach(r => list.appendChild(el("li", "", r)));
  card.append(head, list);
  if (c.refused.length) card.append(el("div", "ap-note", tr("gNot") + ": " + c.refused.join(", ")));
  if (c.has_remainder) card.append(el("div", "ap-note", tr("gRest")));
  const timer = el("div", "ap-timer"); const bar = el("i");
  const left = Math.max(1, (Date.parse(c.expires_at) - Date.now()) / 1000);
  if (isFinite(left)) bar.style.setProperty("--ap-s", Math.min(left, 3600) + "s");
  timer.appendChild(bar);
  const btns = el("div", "ap-btns");
  const no = el("button", "deny", tr("gCancel")), yes = el("button", "allow", tr("gSave"));
  [no, yes].forEach(b => { b.type = "button"; });
  btns.append(no, yes); card.append(timer, btns);
  history.appendChild(card); scrollDown();
  grantAsk = { id: c.confirm_id, card };
  const act = (e, type) => { if (e.isTrusted && grantAsk && grantAsk.id === c.confirm_id) send({ type, confirm_id: c.confirm_id }); };
  yes.onclick = e => act(e, "grant_save");
  no.onclick = e => act(e, "grant_cancel");
}
function resolveConfirm(d) {
  if (!grantAsk || grantAsk.id !== d.confirm_id) return;
  const { card } = grantAsk; grantAsk = null;
  const label = d.reason === "saved" ? tr("gSaved") : d.reason === "timeout" ? tr("gLate") : tr("gCancelled");
  card.className = "approve";
  card.replaceChildren(el("div", "ap-done", label));
  setSub(running ? "работает…" : "готов", running ? "var(--accent)" : undefined);
}

/* ---------- question card (the user's own words; never an approval) ---------- */
function showQuestion(q) {
  openChat(false);
  island.dataset.tone = "ask"; setSub(tr("sub"), "var(--accent)"); setThinking(tr("waiting"), "");
  const card = el("div", "ask"); card.setAttribute("role", "group"); card.setAttribute("aria-label", tr("ask"));
  const head = el("div", "ask-head"); head.append(el("div", "ic", "?"), tr("ask"));
  const body = el("div", "ask-q", q.question);
  const opts = el("div", "ask-opts");
  const field = el("input", "ask-in"); field.maxLength = 1000; field.placeholder = tr("ph");
  field.setAttribute("aria-label", tr("field")); field.autocomplete = "off";
  const go = el("button", "ask-send", "\u2192"); go.title = tr("send"); go.setAttribute("aria-label", tr("send"));
  const row = el("div", "ask-row"); row.append(field, go);
  const timer = el("div", "ap-timer"); const bar = el("i");
  const left = Math.max(1, (Date.parse(q.expires_at) - Date.now()) / 1000);
  if (isFinite(left)) bar.style.setProperty("--ap-s", Math.min(left, 3600) + "s");
  timer.appendChild(bar);
  card.append(head, body);
  q.options.forEach(o => {
    const b = el("button", "ask-opt", o); b.type = "button"; b.setAttribute("aria-label", o);
    b.onclick = e => answerQuestion(e, q.question_id, o);
    opts.appendChild(b);
  });
  if (q.options.length) card.append(opts);
  card.append(row, timer);
  history.appendChild(card); scrollDown();
  question = { id: q.question_id, card };
  go.onclick = e => answerQuestion(e, q.question_id, field.value);
  field.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) answerQuestion(e, q.question_id, field.value); });
  refreshInput();
}
function answerQuestion(e, id, text) {
  text = String(text).trim();
  if (!e.isTrusted || !question || question.id !== id || !text) return;
  question.card.querySelectorAll("button, input").forEach(c => { c.disabled = true; });
  send({ type: "answer_question", question_id: id, text: text.slice(0, 1000) });
}
function resolveQuestion(d) {
  if (!question || question.id !== d.question_id) return;
  const { card } = question; question = null;
  const done = el("div", "ap-done", d.reason === "answered" ? tr("sent") : d.reason === "timeout" ? tr("late") : tr("closed"));
  card.replaceChildren(done);
  setSub(running ? "работает…" : "готов", running ? "var(--accent)" : undefined);
  refreshInput();
  if (running) { setThinking(tr("think"), ""); setState("thinking"); }
}

/* ---------- voice (push-to-talk; the transcript is plain untrusted text) ---------- */
function toggleMic(e) {
  if (!e.isTrusted || !voice.on || (approval && approval.voiceOnly)) return;
  if (voice.state === "listening") send({ type: "voice_stop" });
  else if (voice.state !== "idle") send({ type: "voice_cancel" });
  else if (approval && approval.voice) send({ type: "voice_start", purpose: "approval", approval_id: approval.id });
  else if (!running || question) send({ type: "voice_start", purpose: "goal" });
}
let voiceDraft = null; // what the person had typed when the microphone opened
let voiceSent = ""; // the text the microphone already sent: never sent a second time from the field
function approvalNote(text) {
  if (!approval) return;
  const old = approval.card.querySelector(".ap-note");
  if (old) old.remove();
  approval.card.insertBefore(el("div", "ap-note", text), approval.anchor);
}
function submitInput() {
  const text = input.value.trim();
  if (question) { // while the agent waits, the main input is the answer
    if (text && voice.state === "idle") { answerQuestion({ isTrusted: true }, question.id, text); input.value = ""; }
    return;
  }
  if (text && text === voiceSent) { input.value = ""; return; }
  if (!text || running || voice.state !== "idle") return;
  send({ type: "submit_goal", text }).then(err => { if (err) setSub("ошибка команды", "var(--err)"); });
  input.value = ""; input.classList.remove("partial");
}

/* ---------- events from Python ---------- */
const handlers = {
  wake_state(e) { wake = e; renderWake(); },
  ready(e) { lang = e.language === "en" ? "en" : "ru"; renderWake(); setSub(e.mode === "mock" ? "готов · mock" : "готов"); if (!running) setState("idle"); },
  run_started(e) {
    setRunning(true); addUser(e.goal); setSub("думает…", "var(--accent)");
    setThinking("Думаю…", ""); setState("thinking");
  },
  progress(e) { setThinking(progressLabel(e), e.tool); },
  approval_request: showApproval,
  capture_bundle_selected(e) {
    if (!approval || approval.id !== e.approval_id) return;
    const button = approval.card.querySelector(".ap-capture-bundle");
    if (button) { button.disabled = true; if (approval.voice) button.textContent += " — " + tr("clickSelected"); }
    const other = approval.card.querySelector(".ap-click-only"); if (other) other.disabled = true;
  },
  click_only_selected(e) {
    if (!approval || approval.id !== e.approval_id) return;
    const button = approval.card.querySelector(".ap-click-only");
    if (button) { button.disabled = true; if (approval.voice) button.textContent += " — " + tr("clickSelected"); }
    const other = approval.card.querySelector(".ap-capture-bundle"); if (other) other.disabled = true;
  },
  approval_resolved: resolveApproval,
  grant_confirm: showConfirm,
  grant_resolved: resolveConfirm,
  question_request: showQuestion,
  question_resolved: resolveQuestion,
  say(e) {
    agentShell().textContent = e.text; scrollDown();
    if (state === "thinking") setThinking(e.text.replace(/\s+/g, " ").slice(0, 60), ""); // the collapsed pill shows it too
  },
  speaking(e) { $("#speak-stop").hidden = !e.active; },
  approval_fallback(e) { // the spoken try did not work: the text buttons stay (or appear)
    if (!approval || approval.id !== e.approval_id) return;
    approval.voice = false;
    const mic = approval.card.querySelector(".ap-mic"); if (mic) mic.disabled = true;
    if (approval.voiceOnly) { // the card now has the normal buttons; the code is no longer valid
      approval.voiceOnly = false;
      approval.codeEl.remove(); approval.listenEl.remove(); approval.btns.append(approval.allow);
      restartTimer(approval, e.expires_at);
    }
    approvalNote(e.message);
  },
  approval_retry(e) { // unclear answer: the same action, a new code
    if (!approval || approval.id !== e.approval_id || !approval.codeEl) return;
    approval.codeEl.textContent = e.prompt;
    restartTimer(approval, e.expires_at);
    approvalNote(e.message);
  },
  voice_ready(e) {
    voice.on = true;
    const mic = $("#mic-btn"); mic.disabled = false; mic.title = "Голос: нажмите и говорите";
    document.querySelectorAll(".ap-mic").forEach(b => { b.disabled = false; });
  },
  voice_state(e) {
    voice.state = e.state; voice.purpose = e.purpose; renderListen();
    if (e.state === "listening" && e.purpose === "goal") {
      if (voiceDraft === null) voiceDraft = input.classList.contains("partial") ? "" : input.value; // keep a typed draft
      input.value = ""; input.classList.add("partial");
    }
    if (e.state === "idle") {
      input.classList.remove("partial");
      if (voiceDraft !== null) { input.value = voiceDraft; voiceDraft = null; } // nothing was sent: the draft comes back
    }
    refreshInput();
    if (e.state === "idle" && e.message) setSub(e.message, "var(--muted)");
    else if (e.state !== "idle") setSub(VOICE_PLACEHOLDER[e.state].replace("…", ""), "var(--accent)");
    else if (!running && !approval) setSub("готов");
  },
  voice_partial(e) { input.value = e.text; },
  voice_final(e) {
    if (e.purpose === "approval") { approvalNote(tr("heard") + ": «" + e.text + "»"); return; }
    input.classList.remove("partial");
    voiceSent = e.submitted ? e.text.trim() : "";
    const draft = voiceDraft && voiceDraft.trim() !== e.text.trim() ? voiceDraft : "";
    voiceDraft = null;
    input.value = e.submitted ? draft : (draft ? draft + " " : "") + e.text;
    if (!e.submitted) setTimeout(() => input.focus(), 60); // Enter or the send button submits
  },
  outcome(e) {
    setRunning(false); approval = null; question = null; grantAsk = null;
    setSub("готов");
    // The island folds at once, whatever it showed. The report waits in the history; a mark on the pill says it was not a clean finish.
    setState("idle", e.outcome === "completed" ? undefined : e.outcome === "failed" ? "err" : "warn");
    const my = epoch;
    stream(e.report, my).then(() => {
      if (my !== epoch) return;
      if (e.speech && e.speech.trim() !== e.report.trim()) agentShell().textContent = e.speech;
      const bits = [OUTCOME_RU[e.outcome] || e.outcome, e.steps + " шаг."];
      history.appendChild(el("div", "meta", bits.join(" · ")));
      e.kept_urls.forEach(addPage);
      scrollDown();
    });
  },
  new_dialog() {
    epoch++; history.replaceChildren(); approval = null; question = null; grantAsk = null;
  },
  error(e) {
    const idle = !running && !approval && !question && !grantAsk && state !== "chat";
    if (!e.ends_run && !idle) { // not the end of the run: keep any waiting card alive
      history.appendChild(el("div", "meta err-note", e.message)); scrollDown();
      if (!approval && !question && !grantAsk) setSub(e.message.slice(0, 60), "var(--err)");
      return;
    }
    setRunning(false); approval = null; question = null; grantAsk = null;
    $("#err-text").textContent = e.message; setState("error");
  },
};
window.deskpilot = {
  onEvent(evt) { const h = evt && Object.hasOwn(handlers, evt.type) ? handlers[evt.type] : null; if (h) h(evt); },
  openChat,
};

/* ---------- user input ---------- */
input.addEventListener("input", () => { voiceSent = ""; }); // a typed edit is a new text
input.addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.isComposing) submitInput();
});
$("#send-btn").onclick = e => { if (e.isTrusted) submitInput(); };
$("#mic-btn").onclick = toggleMic;
$("#wake-btn").onclick = e => { if (e.isTrusted && wake) send({ type: "set_wake", enabled: !wake.enabled }); };
// The click must not bubble to the island: it would see the idle pill and open the chat again.
$("#collapse").onclick = e => { e.stopPropagation(); collapse(); };
$("#speak-stop").onclick = e => { if (e.isTrusted) send({ type: "stop_speech" }); };
$("#open-settings").onclick = e => { if (e.isTrusted) send({ type: "open_settings" }); };
$("#err-close").onclick = e => { e.stopPropagation(); setState("idle"); };
$("#th-stop").onclick = $("#ch-stop").onclick = () => send({ type: "stop" });
// Nothing is cleared here: the page clears on `new_dialog`, which Python sends only when the
// history really was cleared. During a run, a question or an approval Python answers "busy".
$("#new-session").onclick = () => { send({ type: "new_session" }); };
island.addEventListener("click", () => { if (state === "idle") openChat(true); });
addEventListener("keydown", e => { if (e.key === "Escape") collapse(); });
// Clicking anywhere outside the capsule deactivates the window: fold back into the capsule.
addEventListener("blur", () => { if (state === "chat") collapse(); });

setState("idle");
const ready = () => { callApi("page_ready"); scheduleBox(); };
if (api()) ready(); else addEventListener("pywebviewready", ready, { once: true });
