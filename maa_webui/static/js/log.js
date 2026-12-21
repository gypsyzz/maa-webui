// The log: one EventSource on /api/log/stream for the whole page (LogStore) and DOM views of it (LogView).
// Reconnects with backoff and resumes after the last seen `seq`, so nothing is lost or shown twice. A new `boot`
// (server restarted, seq starts again at 1) clears the log and takes it from the beginning.

import {h, icon} from "./dom.js";
import {bindText} from "./i18n.js";
import {at} from "./prefix.js";

export const MAX_LINES = 3000;

export class LogStore {
  constructor(onState) {
    this.onState = onState;
    this.lines = [];
    this.lastSeq = 0;
    this.boot = null;
    this.views = new Set();
    this.source = null;
    this.retryMs = 1000;
    this.retryTimer = null;
    this.connected = false;
    this.statusListeners = new Set();
  }

  connect() {
    clearTimeout(this.retryTimer);
    if (this.source) this.source.close();
    const params = new URLSearchParams({after: String(this.lastSeq)});
    if (this.boot) params.set("boot", this.boot);
    const source = new EventSource(at(`/api/log/stream?${params}`));
    this.source = source;
    source.addEventListener("hello", (event) => this.hello(parse(event.data)));
    source.addEventListener("line", (event) => {
      this.retryMs = 1000;
      this.add(parse(event.data));
    });
    source.addEventListener("state", (event) => {
      this.setConnected(true);
      this.retryMs = 1000;
      const run = parse(event.data);
      if (run && this.onState) this.onState(run);
    });
    // The timer switch changed (DESIGN 12.4), here or from the instance selector.
    source.addEventListener("enabled", () => this.onEnabled && this.onEnabled());
    // The depot stock changed (DESIGN 9.4): a scan has completed or a battle has dropped something.
    source.addEventListener("depot", () => this.onDepot && this.onDepot());
    // The stage table's drops have arrived (DESIGN 6.4).
    source.addEventListener("stages", () => this.onStages && this.onStages());
    // The server has moved a base plan of the task list on (DESIGN 9.6).
    source.addEventListener("queue", () => this.onQueue && this.onQueue());
    // A Recruit task has read the recruitment permits (DESIGN 9.7): the new number and when.
    source.addEventListener("permits", (event) => this.onPermits && this.onPermits(parse(event.data)));
    // The first-visit hint has ended: a device has answered, or it was dismissed on another page (DESIGN 11).
    source.addEventListener("setup_hint", () => this.onSetupHint && this.onSetupHint());
    // The label of the top row may have changed: a new web UI release, a failed automatic MAA update (DESIGN 13, 10).
    source.addEventListener("webui", () => this.onWebui && this.onWebui());
    // The MAA installation has changed (an update here or in another instance): versions to load again (DESIGN 10).
    source.addEventListener("versions", () => this.onVersions && this.onVersions());
    source.addEventListener("open", () => this.setConnected(true));
    source.addEventListener("error", () => {
      // Reconnect ourselves (with backoff and `after`) instead of relying on the browser's fixed retry.
      if (this.source !== source) return;
      source.close();
      this.source = null;
      this.setConnected(false);
      this.retryTimer = setTimeout(() => this.connect(), this.retryMs);
      this.retryMs = Math.min(this.retryMs * 2, 30000);
    });
  }

  setConnected(value) {
    if (this.connected === value) return;
    this.connected = value;
    for (const listener of this.statusListeners) listener(value);
  }

  hello(info) {
    if (!info || typeof info.boot !== "string") return;
    if (this.boot && info.boot !== this.boot) {
      // Another server process: its seq started again at 1, and the stream (asked with our old boot) sends
      // the log from the beginning.
      this.lines = [];
      this.lastSeq = 0;
      for (const view of this.views) view.reset();
    }
    this.boot = info.boot;
  }

  add(line) {
    if (!line || typeof line.seq !== "number" || line.seq <= this.lastSeq) return;
    this.lastSeq = line.seq;
    this.lines.push(line);
    if (this.lines.length > MAX_LINES) this.lines.splice(0, this.lines.length - MAX_LINES);
    for (const view of this.views) view.push(line);
  }
}

function parse(text) {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

// "2026-12-15T07:03:09+08:00" -> "07:03:09" (the server's local time, as in maa's own log).
function timeOf(ts) {
  const match = typeof ts === "string" ? ts.match(/T(\d{2}:\d{2}:\d{2})/) : null;
  return match ? match[1] : "";
}

const NEAR_BOTTOM = 24;

export class LogView {
  // options: {titleKey, sinceSeq (only lines after it), compact}
  constructor(store, {titleKey = "log.title", sinceSeq = 0, compact = false} = {}) {
    this.store = store;
    this.sinceSeq = sinceSeq;
    this.stick = true;
    this.savedTop = null;
    this.pendingLines = [];
    this.frame = null;

    this.list = h("ol", {class: "log-lines"});
    this.empty = h("p", {class: "log-empty", i18n: "log.empty"});
    // role=log would announce every line; the run badge announces state changes instead.
    this.scroller = h("div", {class: "log-scroll", tabIndex: 0, attrs: {role: "log", "aria-live": "off"}}, this.empty, this.list);
    this.scroller.addEventListener("scroll", () => this.onScroll(), {passive: true});
    this.jump = h("button", {type: "button", class: "log-jump", hidden: true, on: {click: () => this.toBottom()}}, icon("arrowDown", 14), h("span", {i18n: "log.jump"}));
    this.status = h("span", {class: "log-status", hidden: true, i18nTitle: "log.reconnecting"});
    bindText(this.status, "log.reconnecting");
    const title = h("h2", {class: "panel-title", i18n: titleKey});
    // Labelled, like 返回键 of the screenshot panel: an icon alone was not recognised. This page's view only.
    const clearButton = h("button", {type: "button", class: "btn btn-small log-clear", i18nTitle: "log.clear_view", on: {click: () => this.clearView()}}, icon("clear", 12), h("span", {i18n: "log.clear"}));
    this.el = h("section", {class: ["log-panel", compact && "log-compact"]}, h("div", {class: "panel-head"}, title, this.status, h("span", {class: "spacer"}), clearButton), h("div", {class: "log-body"}, this.scroller, this.jump));
    store.statusListeners.add((connected) => (this.status.hidden = connected));
    store.views.add(this);
    this.renderAll();
  }

  destroy() {
    this.store.views.delete(this);
    this.el.remove();
  }

  updateEmpty() {
    this.empty.hidden = this.list.childElementCount > 0 || this.pendingLines.length > 0;
  }

  renderAll() {
    this.list.replaceChildren();
    this.pendingLines = this.store.lines.filter((line) => line.seq > this.sinceSeq);
    this.updateEmpty();
    this.schedule();
  }

  reset() {
    this.sinceSeq = 0;
    this.pendingLines = [];
    this.list.replaceChildren();
    this.updateEmpty();
  }

  push(line) {
    if (line.seq <= this.sinceSeq) return;
    this.pendingLines.push(line);
    if (this.pendingLines.length > MAX_LINES) this.pendingLines.splice(0, this.pendingLines.length - MAX_LINES);
    this.schedule();
  }

  schedule() {
    if (this.frame) return;
    // requestAnimationFrame does not run in hidden tabs; a timer still batches there.
    const run = () => {
      this.frame = null;
      this.flush();
    };
    this.frame = document.hidden ? setTimeout(run, 250) : requestAnimationFrame(run);
  }

  flush() {
    if (!this.pendingLines.length) return;
    const atBottom = this.stick;
    const fragment = document.createDocumentFragment();
    for (const line of this.pendingLines) fragment.append(this.lineElement(line));
    this.pendingLines = [];
    this.list.append(fragment);
    const extra = this.list.childElementCount - MAX_LINES;
    for (let index = 0; index < extra; index++) this.list.firstElementChild.remove();
    this.updateEmpty();
    if (atBottom) this.scroller.scrollTop = this.scroller.scrollHeight;
  }

  lineElement(line) {
    const level = ["info", "warn", "error", "debug"].includes(line.level) ? line.level : "info";
    return h("li", {class: ["log-line", `log-${level}`], dataset: {seq: String(line.seq)}}, h("time", {class: "log-time", text: timeOf(line.ts), title: line.ts || ""}), h("span", {class: "log-text", text: line.text}));
  }

  onScroll() {
    if (!this.visible()) return;
    const {scrollTop, scrollHeight, clientHeight} = this.scroller;
    this.stick = scrollHeight - scrollTop - clientHeight <= NEAR_BOTTOM;
    this.jump.hidden = this.stick;
  }

  visible() {
    return this.scroller.clientHeight > 0;
  }

  toBottom() {
    this.stick = true;
    this.jump.hidden = true;
    this.scroller.scrollTop = this.scroller.scrollHeight;
  }

  // Clears the page only; the server's log is untouched.
  clearView() {
    this.sinceSeq = this.store.lastSeq;
    this.pendingLines = [];
    this.list.replaceChildren();
    this.updateEmpty();
    this.toBottom();
  }

  // Called by the views around hiding / showing the panel, so its scroll position survives.
  saveScroll() {
    if (this.visible()) this.savedTop = this.scroller.scrollTop;
  }

  restoreScroll() {
    if (this.stick) this.scroller.scrollTop = this.scroller.scrollHeight;
    else if (this.savedTop !== null) this.scroller.scrollTop = this.savedTop;
  }
}
