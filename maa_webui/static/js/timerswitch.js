// The timer switch (DESIGN 12.4): a button with role="switch" that says its state in words (定时已启用 / 定时已停用)
// and moves a knob, so it reads without colour. Used in the top bar of every instance and on every box of the instance
// selector. Enter and Space work as on any button.

import {h} from "./dom.js";
import {t} from "./i18n.js";

// `label`: the accessible name (the visible text is the state). `onToggle(on)`: asked to switch to `on`.
export function createTimerSwitch({label, onToggle, className}) {
  const text = h("span", {class: "timer-switch-text"});
  const button = h("button", {type: "button", class: ["timer-switch", className], attrs: {role: "switch", "aria-checked": "true", "aria-label": label}}, h("span", {class: "timer-switch-track", attrs: {"aria-hidden": "true"}}, h("span", {class: "timer-switch-knob"})), text);
  button.addEventListener("click", (event) => {
    // Never a click on what lies under it (the selector's box is a link next to it, not around it).
    event.preventDefault();
    event.stopPropagation();
    if (button.disabled || button.dataset.busy === "true") return;
    onToggle(button.getAttribute("aria-checked") !== "true");
  });
  return {
    el: button,
    set(on, {usable = true, busy = false, name = label} = {}) {
      button.setAttribute("aria-checked", String(on));
      button.setAttribute("aria-label", name);
      button.dataset.on = String(on);
      button.dataset.busy = String(busy);
      button.disabled = !usable;
      text.textContent = t(on ? "timers.on" : "timers.off");
    },
  };
}
