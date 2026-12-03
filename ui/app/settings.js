"use strict";
/* DeskPilot settings page: shows settings events from Python and sends only open_settings /
   save_settings. Every value goes in through value/textContent; nothing is evaluated.
   Validation and the hard ceilings live in Python. */
const $ = s => document.querySelector(s);
const FIELDS = ["language", "model_id", "strong_model_id", "approvals_modify", "approvals_dangerous", "hotkey", "command_timeout_s"];

const api = () => (window.pywebview && window.pywebview.api) || null;
const callApi = (name, ...args) => { const a = api(); return a ? a[name](...args).catch(() => "") : Promise.resolve(""); };
const send = command => callApi("send", command);

function status(text, kind) {
  const s = $("#status");
  s.textContent = text;
  s.className = kind || "";
}
function fill(state) {
  FIELDS.forEach(name => { $("#" + name).value = String(state.values[name]); });
  $("#timeout-max").textContent = "(1–" + state.timeout_max_s + ")";
  const roots = $("#roots");
  roots.replaceChildren(...state.allowed_roots.map(r => { const li = document.createElement("li"); li.textContent = r; return li; }));
  $("#sandbox").textContent = state.sandbox_dir || "не задана";
}
const handlers = {
  settings_state(e) { fill(e); status(e.saved ? "Сохранено. Применится к следующему запросу." : "", e.saved ? "ok" : ""); },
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
  const t = Number(values.command_timeout_s);
  values.command_timeout_s = Number.isInteger(t) && values.command_timeout_s !== "" ? t : values.command_timeout_s;
  status("Сохраняю…");
  send({ type: "save_settings", values });
});

const ready = () => callApi("page_ready").then(() => send({ type: "open_settings" }));
if (api()) ready(); else addEventListener("pywebviewready", ready, { once: true });
