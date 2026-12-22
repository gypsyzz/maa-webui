// Instance selector (DESIGN 12.3), the gateway's own page (DESIGN 12.5): one large box per instance, two per row, the
// main instance first. A box is a plain link to that instance's 一键长草, /<slug>/farm. The run states come from
// /api/instances every 5 s while the page is visible; the boxes are there before the first answer.
//
// Each box has the instance's timer switch (DESIGN 12.4) in a strip at its foot. The strip is not part of the link, so
// a click on the switch, or beside it, never opens the instance. The gateway passes the switch on to the instance.
//
// At the right end of the top bar, when the gateway can add users, a button 添加用户 that opens a small panel under it
// with a form asking for a name (DESIGN 12.5): the gateway chooses the rest, and the new user's device is then set in
// its own 设置. When the top bar is short of room, the title gives way; the button keeps its text.

import {errorText, get, post} from "./api.js";
import {h, icon} from "./dom.js";
import {formatTime, initI18n, t} from "./i18n.js";
import {addErrorText, boxHref, boxName, nameUsable, rowsFor, sameInstances, statusLine, switchFor} from "./instances.js";
import {createTimerSwitch} from "./timerswitch.js";

const POLL_MS = 5000;
const MARKS = {starting: "play", running: "play", stopping: "stop", offline: "x"};
const NAME_MAX = 40;

const grid = document.getElementById("instances");
const strings = JSON.parse(grid.dataset.strings || "{}");
initI18n({zh: strings, en: strings}, document.body.dataset.lang);

let shown = [];
let boxes = [];
let asking = false;
let askAgain = false; // a switch changed while a poll was under way: ask once more when it ends
// slug -> {on, at}: a switch changed here. An answer asked for before that change does not undo it on the page.
const switched = new Map();

function render(list) {
  shown = list.map(({slug, name, main}) => ({slug, name, main: Boolean(main)}));
  boxes = shown.map((entry) => {
    const label = boxName(entry, t);
    const mark = h("span", {class: "instance-box-mark", attrs: {"aria-hidden": "true"}});
    const text = h("span", {class: "instance-box-text"});
    const timer = h("span", {class: "instance-box-timer", hidden: true});
    const link = h("a", {class: "instance-box", href: boxHref(entry.slug), dataset: {state: "unknown"}}, h("span", {class: "instance-box-name", text: label, title: label}), h("span", {class: "instance-box-status"}, mark, text), timer);
    const name = t("timers.label_for", {name: label});
    const box = {link, mark, text, timer, entry: {...entry}, busy: false};
    box.control = createTimerSwitch({label: name, className: "box-switch", onToggle: (on) => toggle(box, on)});
    box.error = h("span", {class: "instance-box-error", attrs: {role: "status"}, hidden: true});
    box.cell = h("div", {class: "instance-cell", dataset: {timers: "on"}}, link, h("div", {class: "instance-box-foot"}, box.error, box.control.el));
    box.name = name;
    return box;
  });
  grid.style.setProperty("--rows", String(rowsFor(shown.length)));
  grid.replaceChildren(...boxes.map((box) => box.cell));
}

function renderSwitch(box) {
  const view = switchFor(box.entry);
  box.cell.dataset.timers = view.usable && !view.on ? "off" : "on";
  box.control.set(view.on, {usable: view.usable && !box.busy, busy: box.busy, name: box.name});
  box.control.el.hidden = !view.usable;
}

async function toggle(box, on) {
  box.busy = true;
  box.error.hidden = true;
  renderSwitch(box);
  try {
    const answer = await post("/api/instances/enabled", {slug: box.entry.slug, enabled: on});
    box.entry.enabled = answer.enabled;
    switched.set(box.entry.slug, {on: answer.enabled, at: Date.now()});
    update(boxes.map((item) => item.entry));
  } catch (error) {
    box.error.textContent = errorText(error);
    box.error.title = errorText(error);
    box.error.hidden = false;
  } finally {
    box.busy = false;
    renderSwitch(box);
  }
  if (asking) askAgain = true;
  else poll();
}

function update(list) {
  list.forEach((entry, index) => {
    const box = boxes[index];
    box.entry = {...entry};
    const line = statusLine(entry, t, formatTime);
    if (box.link.dataset.state !== line.state) {
      box.link.dataset.state = line.state;
      box.mark.replaceChildren(...(MARKS[line.state] ? [icon(MARKS[line.state], 14)] : []));
    }
    box.text.textContent = line.text;
    box.text.title = line.text;
    box.timer.textContent = line.timer;
    box.timer.hidden = !line.timer;
    renderSwitch(box);
  });
}

async function poll() {
  if (asking) return;
  asking = true;
  const askedAt = Date.now();
  try {
    const list = await get("/api/instances");
    if (!Array.isArray(list)) return;
    for (const entry of list) {
      const mine = switched.get(entry.slug);
      if (mine && mine.at > askedAt && entry.state !== "offline") Object.assign(entry, {enabled: mine.on, next_timer: mine.on ? entry.next_timer : null});
    }
    if (!sameInstances(list, shown)) render(list);
    update(list);
  } catch {
    // Keep the last states; the boxes stay links.
  } finally {
    asking = false;
    if (askAgain) {
      askAgain = false;
      poll();
    }
  }
}

// 添加用户 in the top bar: the button, and the panel it opens under the top bar (name, 添加, 取消, one line for an error).
// The panel lies over the boxes. Escape closes it and gives the button the focus; 取消 or a click outside closes it
// without that (a focus ring would look like a selection); nothing closes it while an add is under way.
function buildAdd() {
  const bar = document.querySelector(".topbar");
  const open = h("button", {type: "button", class: "btn selector-add-open", attrs: {"aria-expanded": "false", "aria-controls": "add-user-panel"}}, icon("plus", 14), h("span", {text: t("selector.add")}));
  const input = h("input", {type: "text", class: "input selector-add-name", placeholder: t("selector.add.name"), attrs: {"aria-label": t("selector.add.name"), maxlength: NAME_MAX, autocomplete: "off"}});
  const submit = h("button", {type: "submit", class: "btn btn-primary", text: t("selector.add.submit"), disabled: true});
  const cancel = h("button", {type: "button", class: "btn", text: t("selector.add.cancel")});
  const error = h("p", {class: "selector-add-error", id: "add-user-error", attrs: {role: "alert"}, hidden: true});
  const panel = h("form", {class: "selector-add-panel", id: "add-user-panel", hidden: true, attrs: {"aria-label": t("selector.add")}}, h("div", {class: "selector-add-row"}, input, submit, cancel), error);
  let busy = false;

  function showError(text) {
    error.textContent = text;
    error.hidden = !text;
    if (text) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  }

  function setBusy(on) {
    busy = on;
    input.disabled = on;
    cancel.disabled = on;
    submit.disabled = on || !nameUsable(input.value);
    submit.textContent = t(on ? "selector.add.busy" : "selector.add.submit");
  }

  function show() {
    panel.hidden = false;
    open.setAttribute("aria-expanded", "true");
    setBusy(false);
    input.focus();
  }

  // Closed and emptied; the button gets the focus only after Escape.
  function close(focus = false) {
    panel.hidden = true;
    open.setAttribute("aria-expanded", "false");
    input.value = "";
    showError("");
    setBusy(false);
    if (focus) open.focus();
  }

  open.addEventListener("click", () => {
    if (busy) return;
    if (panel.hidden) show();
    else close();
  });
  input.addEventListener("input", () => {
    showError("");
    submit.disabled = busy || !nameUsable(input.value);
  });
  cancel.addEventListener("click", () => close());
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || panel.hidden || busy) return;
    event.preventDefault();
    close(true);
  });
  document.addEventListener("pointerdown", (event) => {
    if (panel.hidden || busy || panel.contains(event.target) || open.contains(event.target)) return;
    close();
  });
  panel.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || !nameUsable(input.value)) return;
    showError("");
    setBusy(true);
    try {
      await post("/api/instances", {name: input.value});
    } catch (failure) {
      setBusy(false);
      showError(addErrorText(failure, t, errorText));
      input.focus();
      return;
    }
    close();
    if (asking) askAgain = true;
    else poll();
  });
  input.setAttribute("aria-describedby", error.id);
  bar.append(open, panel);
}

// The title gives way first: cut with its ellipsis, and hidden once there would be hardly more than the ellipsis left.
function squeezeTitle() {
  const title = document.querySelector(".selector-title");
  if (!title || typeof ResizeObserver === "undefined") return;
  new ResizeObserver(() => {
    title.classList.toggle("is-squeezed", title.clientWidth < 2 * parseFloat(getComputedStyle(title).fontSize));
  }).observe(title);
}

let initial = [];
try {
  initial = JSON.parse(grid.dataset.instances || "[]");
} catch {
  initial = [];
}
render(initial);
update(initial);
if (grid.dataset.canAdd === "true") buildAdd();
squeezeTitle();
poll();
setInterval(() => {
  if (document.visibilityState === "visible") poll();
}, POLL_MS);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") poll();
});
