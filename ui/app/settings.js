"use strict";
/* DeskPilot settings page: shows settings events from Python and sends only open_settings /
   save_settings. Every value goes in through value/textContent; nothing is evaluated.
   Validation and the hard ceilings live in Python. */
const $ = s => document.querySelector(s);
const FIELDS = ["language", "model_id", "strong_model_id", "approvals_modify", "approvals_dangerous", "hotkey", "stop_hotkey", "wake_phrase", "command_timeout_s"];
const SWITCHES = ["wake_enabled", "speech_enabled", "voice_auto_submit"];

let wakeDirty = false; // the user changed the box and has not saved yet
const api = () => (window.pywebview && window.pywebview.api) || null;
const callApi = (name, ...args) => { const a = api(); return a ? a[name](...args).catch(() => "") : Promise.resolve(""); };
const send = command => callApi("send", command);

function status(text, kind) {
  const s = $("#status");
  s.textContent = text;
  s.className = kind || "";
}
function fillGrants(grants) {
  $("#grants").replaceChildren(...grants.map(g => {
    const li = document.createElement("li");
    const text = document.createElement("span");
    text.textContent = g.text;
    const del = document.createElement("button");
    del.type = "button";
    del.className = "small";
    del.textContent = "Удалить";
    del.addEventListener("click", e => { if (e.isTrusted) send({ type: "remove_grant", grant_id: g.id }); });
    li.append(text, del);
    return li;
  }));
  $("#grants-empty").hidden = grants.length > 0;
  $("#grants-clear").hidden = grants.length === 0;
}
function fill(state) {
  FIELDS.forEach(name => { $("#" + name).value = String(state.values[name]); });
  SWITCHES.forEach(name => { $("#" + name).checked = state.values[name] === true; });
  wakeDirty = false;
  $("#voice_note").textContent = state.voice_note || "";
  fillGrants(state.grants);
  $("#timeout-max").textContent = "(1–" + state.timeout_max_s + ")";
  const roots = $("#roots");
  roots.replaceChildren(...state.allowed_roots.map(r => { const li = document.createElement("li"); li.textContent = r; return li; }));
  $("#sandbox").textContent = state.sandbox_dir || "не задана";
}
const handlers = {
  settings_state(e) { fill(e); status(e.saved ? "Сохранено. Фраза, озвучивание и отправка речи уже действуют, остальное — со следующего запроса." : "", e.saved ? "ok" : ""); },
  wake_state(e) { if (!wakeDirty) $("#wake_enabled").checked = e.enabled === true; },  // the island's switch: only this box, never over an unsaved change
  grants_state(e) { fillGrants(e.grants); },  // only the list: unsaved edits stay
  settings_error(e) { status(e.message, "err"); },
};
window.deskpilot = {
  onEvent(evt) { const h = evt && Object.hasOwn(handlers, evt.type) ? handlers[evt.type] : null; if (h) h(evt); },
};

$("#form").addEventListener("submit", e => {
  e.preventDefault();
  if (!e.isTrusted) return;
  const values = {};
  FIELDS.forEach(name => { values[name] = $("#" + name).value.trim(); });
  SWITCHES.forEach(name => { values[name] = $("#" + name).checked; });
  const t = Number(values.command_timeout_s);
  values.command_timeout_s = Number.isInteger(t) && values.command_timeout_s !== "" ? t : values.command_timeout_s;
  status("Сохраняю…");
  send({ type: "save_settings", values });
});

$("#wake_enabled").addEventListener("change", () => { wakeDirty = true; });
$("#grants-clear").addEventListener("click", e => { if (e.isTrusted) send({ type: "clear_grants" }); });

const ready = () => callApi("page_ready").then(() => send({ type: "open_settings" }));
if (api()) ready(); else addEventListener("pywebviewready", ready, { once: true });
