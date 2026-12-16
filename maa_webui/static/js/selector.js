// Instance selector (DESIGN 12.3): one large box per instance, two per row, the main instance first. A box is a plain
// link to that instance's 一键长草 on the host name this page was opened with. The run states come from
// /api/instances every 5 s while the page is visible; the boxes are there before the first answer.

import {get} from "./api.js";
import {h, icon} from "./dom.js";
import {formatTime, initI18n, t} from "./i18n.js";
import {boxHref, boxName, rowsFor, sameInstances, statusLine} from "./instances.js";

const POLL_MS = 5000;
const MARKS = {starting: "play", running: "play", stopping: "stop", offline: "x"};

const grid = document.getElementById("instances");
const strings = JSON.parse(grid.dataset.strings || "{}");
initI18n({zh: strings, en: strings}, document.body.dataset.lang);

let shown = [];
let boxes = [];
let asking = false;

function render(list) {
  shown = list.map(({name, port, main}) => ({name, port, main: Boolean(main)}));
  boxes = shown.map((entry) => {
    const label = boxName(entry, t);
    const mark = h("span", {class: "instance-box-mark", attrs: {"aria-hidden": "true"}});
    const text = h("span", {class: "instance-box-text"});
    const timer = h("span", {class: "instance-box-timer", hidden: true});
    const link = h("a", {class: "instance-box", href: boxHref(location.href, entry.port), dataset: {state: "unknown"}}, h("span", {class: "instance-box-name", text: label, title: label}), h("span", {class: "instance-box-status"}, mark, text), timer);
    return {link, mark, text, timer};
  });
  grid.style.setProperty("--rows", String(rowsFor(shown.length)));
  grid.replaceChildren(...boxes.map((box) => box.link));
}

function update(list) {
  list.forEach((entry, index) => {
    const box = boxes[index];
    const line = statusLine(entry, t, formatTime);
    if (box.link.dataset.state !== line.state) {
      box.link.dataset.state = line.state;
      box.mark.replaceChildren(...(MARKS[line.state] ? [icon(MARKS[line.state], 14)] : []));
    }
    box.text.textContent = line.text;
    box.text.title = line.text;
    box.timer.textContent = line.timer;
    box.timer.hidden = !line.timer;
  });
}

async function poll() {
  if (asking) return;
  asking = true;
  try {
    const list = await get("/api/instances");
    if (!Array.isArray(list)) return;
    if (!sameInstances(list, shown)) render(list);
    update(list);
  } catch {
    // Keep the last states; the boxes stay links.
  } finally {
    asking = false;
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
