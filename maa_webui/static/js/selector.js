// Instance selector (DESIGN 12.3): one large box per instance, two per row, the main instance first. A box is a plain
// link to that instance's 一键长草 on the host name this page was opened with. The run states come from
// /api/instances every 5 s while the page is visible; the boxes are there before the first answer.
//
// Each box has the instance's timer switch (DESIGN 12.4) in a strip at its foot. The strip is not part of the link, so
// a click on the switch, or beside it, never opens the instance. The main instance passes the switch on to the others.

import {errorText, get, post} from "./api.js";
import {h, icon} from "./dom.js";
import {formatTime, initI18n, t} from "./i18n.js";
import {boxHref, boxName, rowsFor, sameInstances, statusLine, switchFor} from "./instances.js";
import {createTimerSwitch} from "./timerswitch.js";

const POLL_MS = 5000;
const MARKS = {starting: "play", running: "play", stopping: "stop", offline: "x"};

const grid = document.getElementById("instances");
const strings = JSON.parse(grid.dataset.strings || "{}");
initI18n({zh: strings, en: strings}, document.body.dataset.lang);

let shown = [];
let boxes = [];
let asking = false;
let askAgain = false; // a switch changed while a poll was under way: ask once more when it ends
// port -> {on, at}: a switch changed here. An answer asked for before that change does not undo it on the page.
const switched = new Map();

function render(list) {
  shown = list.map(({name, port, main}) => ({name, port, main: Boolean(main)}));
  boxes = shown.map((entry) => {
    const label = boxName(entry, t);
    const mark = h("span", {class: "instance-box-mark", attrs: {"aria-hidden": "true"}});
    const text = h("span", {class: "instance-box-text"});
    const timer = h("span", {class: "instance-box-timer", hidden: true});
    const link = h("a", {class: "instance-box", href: boxHref(location.href, entry.port), dataset: {state: "unknown"}}, h("span", {class: "instance-box-name", text: label, title: label}), h("span", {class: "instance-box-status"}, mark, text), timer);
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
    const answer = await post("/api/instances/enabled", {port: box.entry.port, enabled: on});
    box.entry.enabled = answer.enabled;
    switched.set(box.entry.port, {on: answer.enabled, at: Date.now()});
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
      const mine = switched.get(entry.port);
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

let initial = [];
try {
  initial = JSON.parse(grid.dataset.instances || "[]");
} catch {
  initial = [];
}
render(initial);
update(initial);
poll();
setInterval(() => {
  if (document.visibilityState === "visible") poll();
}, POLL_MS);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") poll();
});
