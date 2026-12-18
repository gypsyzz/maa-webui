// Toasts, modal dialogs (native <dialog>) and the saved / failed indicator.

import {h, icon} from "./dom.js";
import {bindText, t} from "./i18n.js";

// Toasts ------------------------------------------------------------------------------------------------------

export function toast(message, level = "info", timeout) {
  const host = document.getElementById("toasts");
  if (!host) return;
  const close = h("button", {type: "button", class: "icon-btn toast-close", i18nLabel: "btn.close", on: {click: () => item.remove()}}, icon("x", 14));
  const body = h("div", {class: "toast-text"});
  if (Array.isArray(message)) {
    body.append(h("strong", {text: message[0]}));
    const list = h("ul");
    for (const line of message.slice(1)) list.append(h("li", {text: line}));
    body.append(list);
  } else {
    body.textContent = message;
  }
  const item = h("div", {class: ["toast", `toast-${level}`], attrs: {role: level === "error" ? "alert" : "status"}}, icon(level === "error" || level === "warn" ? "warn" : "info", 16), body, close);
  host.append(item);
  const ms = timeout ?? (level === "error" ? 9000 : level === "warn" ? 7000 : 3500);
  if (ms > 0) setTimeout(() => item.remove(), ms);
  while (host.children.length > 5) host.firstElementChild.remove();
}

// Dialogs ------------------------------------------------------------------------------------------------------

// openDialog({titleKey | title, body: Node, buttons: [{key, value, primary, danger, action, focus}]}) -> Promise<value | null>.
// `action` may be async; returning false keeps the dialog open (e.g. to show an error inside it). `focus`: the button
// that has the focus when the dialog opens (else `initialFocus`, else the browser's first focusable element).
export function openDialog({title, titleKey, body, buttons, wide = false, initialFocus}) {
  return new Promise((resolve) => {
    const dialog = h("dialog", {class: ["dialog", wide && "dialog-wide"]});
    const heading = h("h2", {class: "dialog-title"});
    if (titleKey) bindText(heading, titleKey);
    else heading.textContent = title || "";
    const footer = h("div", {class: "dialog-buttons"});
    let result = null;
    let focused = initialFocus;
    for (const spec of buttons || [{key: "btn.confirm", value: true, primary: true}]) {
      const button = h("button", {type: "button", class: ["btn", spec.primary && "btn-primary", spec.danger && "btn-danger"], i18n: spec.key});
      if (spec.focus) focused = button;
      button.addEventListener("click", async () => {
        if (spec.action) {
          button.disabled = true;
          let outcome;
          try {
            outcome = await spec.action();
          } finally {
            button.disabled = false;
          }
          if (outcome === false) return;
          result = outcome === undefined ? spec.value : outcome;
        } else {
          result = spec.value;
        }
        dialog.close();
      });
      footer.append(button);
    }
    dialog.append(heading, h("div", {class: "dialog-body"}, body || []), footer);
    dialog.addEventListener("close", () => {
      dialog.remove();
      resolve(result);
    });
    document.body.append(dialog);
    dialog.showModal();
    if (focused) focused.focus();
  });
}

// `safe`: which button is the safe default. "ok" (the default): the confirming button is the prominent one. "cancel":
// 取消 is, and has the focus when the dialog opens, so Enter and Escape both cancel; the confirming button is plain.
export async function confirmDialog({title, titleKey, message, okKey = "btn.confirm", danger = false, safe = "ok"}) {
  const body = h("p", {class: "dialog-message", text: message});
  const cancelFirst = safe === "cancel";
  const buttons = [
    {key: "btn.cancel", value: false, primary: cancelFirst, focus: cancelFirst},
    {key: okKey, value: true, primary: !cancelFirst && !danger, danger},
  ];
  const value = await openDialog({title, titleKey, body, buttons});
  return value === true;
}

export async function promptDialog({titleKey, labelKey, value = "", placeholder = ""}) {
  const input = h("input", {type: "text", class: "input", value, placeholder});
  const label = h("label", {class: "dialog-field"}, h("span", {i18n: labelKey}), input);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      input.closest("dialog").querySelector(".btn-primary").click();
    }
  });
  const result = await openDialog({titleKey, body: label, initialFocus: input, buttons: [{key: "btn.cancel", value: null}, {key: "btn.confirm", primary: true, action: () => input.value}]});
  return result === null ? null : String(result);
}

// Saved / failed indicator in the top bar --------------------------------------------------------------------------

let saveTimer = null;
const saving = new Map();

// state: "pending" | "saving" | "saved" | "failed", per document (queue / config).
export function setSaveState(doc, state) {
  saving.set(doc, state);
  const el = document.getElementById("save-state");
  if (!el) return;
  const states = [...saving.values()];
  const shown = states.includes("failed") ? "failed" : states.includes("saving") || states.includes("pending") ? "saving" : "saved";
  el.dataset.state = shown;
  el.hidden = false;
  bindText(el, shown === "failed" ? "msg.save_failed" : shown === "saving" ? "msg.saving" : "msg.saved");
  clearTimeout(saveTimer);
  if (shown === "saved") saveTimer = setTimeout(() => (el.hidden = true), 2500);
}

export function stateText(run) {
  return t(`state.${run && run.state ? run.state : "idle"}`);
}
