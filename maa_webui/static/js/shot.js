// Collapsible screenshot panel (GET /api/screenshot.png) in the side column of 一键长草 and 牛杂. The picture refreshes
// every 3 s while the panel is open, a view with the side column is shown and the browser tab is visible; one request
// at a time. When that becomes true again, a picture older than the interval is replaced at once.
//
// With MAA_WEBUI_TOUCH=1 on the server and 仅查看 unticked, the picture also taps, swipes and long-presses the device
// and a Back button sends the back key (DESIGN 9.3, rules in touch.js). 仅查看 is ticked by default; then the picture
// is only a picture and the Back button is hidden. While a task runs nothing is sent, unless it is paused: the 暂停 /
// 继续 button of the head row (9.8) shows while a task runs, whatever the two say.
//
// The head row keeps one height and never wraps, and the hint sits in it, so the picture never moves because of a hint.
// Short of room, the space between the controls shrinks, then the title's text goes (the toggle keeps its name); only
// then is a hint cut to two lines.

import {errorText, post} from "./api.js";
import {clear, h, icon, iconButton, nextId} from "./dom.js";
import {bindText, onLangChange, t} from "./i18n.js";
import {at, storageKey} from "./prefix.js";
import {config, runState} from "./store.js";
import {blockReason, gestureAction, leftText, pauseShown, resumeDeadline, runBlocks, toImagePoint} from "./touch.js";

const INTERVAL_MS = 3000;
// Per instance: behind the gateway all instances share one origin (DESIGN 12.5), and 仅查看 must not change elsewhere.
const STORAGE_KEY = storageKey("maa-webui.screenshot");
const AFTER_ACTION_MS = [400, 1000]; // new pictures after an action: the game animates
const FIT_STEPS = ["tight", "tighter", "no-title"]; // what the head row gives up when short of room, in order

function loadPrefs() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY)) || {};
  } catch {
    return {};
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export class ShotPanel {
  constructor() {
    const prefs = loadPrefs();
    this.open = prefs.open === true;
    this.viewOnly = prefs.view_only !== false;
    this.active = false;
    this.busy = false;
    this.inflight = null;
    this.timer = null;
    this.url = null;
    this.shotAt = 0; // when the last capture started (ms)
    this.pictureAt = 0; // when the picture shown was taken (ms)
    this.failed = false; // the last refresh failed
    this.acting = false; // one touch action at a time, until the picture after it is shown
    this.gesture = null;
    this.pauseRun = null; // the run object the deadline below was taken from
    this.pauseDeadline = null; // when a paused run continues by itself, on performance.now()'s clock
    this.pauseTimer = null;

    const bodyId = nextId("shot");
    this.toggle = h("button", {type: "button", class: "shot-toggle", attrs: {"aria-expanded": String(this.open), "aria-controls": bodyId}, on: {click: () => this.setOpen(!this.open)}}, icon("right", 14), h("span", {class: "panel-title", i18n: "shot.title"}));
    this.refreshButton = iconButton("refresh", "btn.refresh", () => this.capture());
    const viewOnlyId = nextId("shot-view-only");
    this.viewOnlyBox = h("input", {type: "checkbox", id: viewOnlyId, checked: this.viewOnly});
    this.viewOnlyBox.addEventListener("change", () => {
      this.viewOnly = this.viewOnlyBox.checked;
      this.save();
      this.renderTouch();
    });
    this.viewOnlyLabel = h("label", {class: "check check-small", htmlFor: viewOnlyId, hidden: true}, this.viewOnlyBox, h("span", {i18n: "shot.view_only"}));
    this.backButton = h("button", {type: "button", class: "btn btn-small shot-back", hidden: true, i18nTitle: "shot.back_title", on: {click: () => this.back()}}, icon("back", 12), h("span", {i18n: "shot.back"}));
    this.pauseLabel = h("span");
    this.pauseLeft = h("span", {class: "shot-pause-left", hidden: true});
    this.pauseButton = h("button", {type: "button", class: "btn btn-small shot-pause", hidden: true, on: {click: () => this.togglePause()}}, icon("pause", 12), this.pauseLabel, this.pauseLeft);
    this.image = h("img", {class: "shot-image", alt: "", hidden: true, draggable: false});
    this.mark = h("span", {class: "shot-mark", hidden: true});
    // Shown in the picture's place while the device's container is off: a black screen of the same size.
    this.offText = h("span", {i18n: "shot.container_off"});
    this.off = h("div", {class: "shot-off", hidden: true}, this.offText);
    this.frame = h("div", {class: "shot-frame"}, this.image, this.off, this.mark);
    // In the head row, in the free width between the pause button and the controls on the right, at most two lines.
    this.hint = h("p", {class: "shot-hint muted", hidden: true});
    this.message = h("p", {class: "shot-message muted"});
    this.body = h("div", {class: "shot-body", id: bodyId, hidden: !this.open}, this.frame, this.message);
    this.head = h("div", {class: "panel-head shot-head"}, this.toggle, this.pauseButton, h("div", {class: "shot-note"}, this.hint), this.backButton, this.viewOnlyLabel, this.refreshButton);
    this.el = h("section", {class: ["panel", "shot-panel", this.open && "open"]}, this.head, this.body);
    bindText(this.message, "shot.empty");
    document.addEventListener("visibilitychange", () => this.resume());
    // The row's room changes with the panel's width (also from hidden to shown) and with the language.
    if (typeof ResizeObserver === "function") new ResizeObserver(() => this.fit()).observe(this.head, {box: "border-box"});
    onLangChange(() => this.fit());

    for (const [type, handler] of Object.entries({pointerdown: this.onDown, pointermove: this.onMove, pointerup: this.onUp, pointercancel: this.onCancel})) this.image.addEventListener(type, handler.bind(this));
    // A long press on a phone must not open the image menu; nothing else of the browser's acts on the picture either.
    for (const type of ["contextmenu", "dragstart"]) this.image.addEventListener(type, (event) => this.interactive() && event.preventDefault());
    runState.on("state", () => this.renderTouch());
    runState.on("run", () => this.renderTouch());
    this.renderTouch();
  }

  save() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({open: this.open, view_only: this.viewOnly}));
    } catch {
      // storage may be unavailable; the panel still works
    }
  }

  setOpen(open) {
    this.open = open;
    this.toggle.setAttribute("aria-expanded", String(open));
    this.el.classList.toggle("open", open);
    this.body.hidden = !open;
    this.fit(); // a hint other than an error shows only while open
    this.save();
    this.resume();
  }

  setActive(active) {
    this.active = active;
    this.resume();
  }

  // The panel opened, back on a view with it, or in a visible tab: take a new picture now if the one shown is old.
  resume() {
    if (this.running() && Date.now() - this.shotAt >= INTERVAL_MS) {
      clearTimeout(this.timer);
      this.timer = null;
      this.capture();
    } else {
      this.schedule(true);
    }
  }

  running() {
    return this.open && this.active && !document.hidden;
  }

  schedule(reset = false) {
    if (reset) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (!this.running() || this.timer || this.busy) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.capture();
    }, INTERVAL_MS);
  }

  capture() {
    if (!this.busy) this.inflight = this.doCapture();
    return this.inflight;
  }

  // A picture taken after now: waits for one already under way (it may have started before an action).
  async captureFresh() {
    if (this.busy) await this.inflight;
    await this.capture();
  }

  async doCapture() {
    this.busy = true;
    this.shotAt = Date.now();
    this.refreshButton.disabled = true;
    try {
      await config.flush(); // the server reads the saved connection settings
      const response = await fetch(at(`/api/screenshot.png?ts=${Date.now()}`), {cache: "no-store"});
      if (!response.ok) {
        let text = `HTTP ${response.status}`;
        let code = null;
        try {
          const body = await response.json();
          if (body && body.error) text = body.error;
          if (body && body.code) code = body.code;
        } catch {
          // not JSON
        }
        throw Object.assign(new Error(text), {code});
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      await new Promise((resolve, reject) => {
        this.image.onload = resolve;
        this.image.onerror = () => reject(new Error("image"));
        this.image.src = url;
      });
      if (this.url) URL.revokeObjectURL(this.url);
      this.url = url;
      this.image.hidden = false;
      this.off.hidden = true;
      this.message.hidden = true;
      this.failed = false;
      this.pictureAt = this.shotAt;
    } catch (error) {
      this.failed = true;
      if (error.code === "container_off") {
        this.showOff();
        return; // finally runs
      }
      this.offText.hidden = true; // e.g. the container is starting: the screen stays black, the message says why
      clear(this.message);
      this.message.hidden = false;
      this.message.classList.add("error-text");
      delete this.message.dataset.i18n;
      this.message.textContent = errorText(error);
    } finally {
      this.busy = false;
      this.refreshButton.disabled = false;
      this.schedule();
    }
  }

  // The container is off: the picture, if there was one, is of a device that no longer runs.
  showOff() {
    this.image.hidden = true;
    this.off.hidden = false;
    this.offText.hidden = false;
    this.message.hidden = true;
  }

  // Touch input -------------------------------------------------------------------------------------------------------

  touchState() {
    return {enabled: runState.touch === true, viewOnly: this.viewOnly, run: runState.run, pictureAt: this.pictureAt, failed: this.failed, now: Date.now()};
  }

  interactive() {
    return runState.touch === true && !this.viewOnly;
  }

  renderTouch() {
    const enabled = runState.touch === true;
    const blocked = runBlocks(runState.run);
    this.viewOnlyLabel.hidden = !enabled;
    // The back key cannot be sent while a task runs (not paused); the row needs the room for the hint then.
    this.backButton.hidden = !this.interactive() || blocked;
    this.frame.classList.toggle("interactive", this.interactive());
    if (!this.interactive()) this.gesture = null;
    // While a task runs the picture sends nothing; the hint goes away by itself when the run ends or is paused.
    if (this.interactive() && blocked) this.showHint("shot.hint_running");
    else if (this.hint.dataset.i18n === "shot.hint_running" || !this.interactive()) this.showHint(null);
    this.renderPause();
    this.fit();
  }

  // The row never grows or wraps. While it would overflow, or a hint would be cut, one step more of FIT_STEPS (app.css):
  // less space, less still, then no title text (the toggle keeps it as its name). A hint that still does not fit in
  // two lines is cut, its full text in the tooltip.
  fit() {
    const head = this.head;
    head.classList.remove(...FIT_STEPS);
    if (!head.clientWidth) return; // not shown (设置): measured again when it is
    // Two lines measure 28 px plus a pixel of the glyphs; a hidden hint measures 0.
    const short = () => head.scrollWidth > head.clientWidth || this.hint.scrollHeight > this.hint.clientHeight + 4;
    for (const step of FIT_STEPS) {
      if (!short()) return;
      head.classList.add(step);
    }
  }

  // Every text of the hint, also an error: the full text is its tooltip, since two lines may cut it.
  showHint(key, text = null) {
    clear(this.hint);
    delete this.hint.dataset.i18n;
    delete this.hint.dataset.i18nTitle;
    this.hint.title = "";
    this.hint.classList.toggle("error-text", Boolean(text));
    if (key) {
      bindText(this.hint, key);
      this.hint.dataset.i18nTitle = key;
      this.hint.title = t(key);
    } else if (text) {
      this.hint.textContent = text;
      this.hint.title = text;
    }
    this.hint.hidden = !key && !text;
    this.fit();
  }

  // 暂停 / 继续 (DESIGN 9.8) -------------------------------------------------------------------------------------------

  // 暂停 while a task runs, 继续 with the time left while it is paused, counted down here every second.
  renderPause() {
    const run = runState.run;
    if (run !== this.pauseRun) {
      this.pauseRun = run;
      this.pauseDeadline = resumeDeadline(run, performance.now());
    }
    clearTimeout(this.pauseTimer);
    this.pauseTimer = null;
    const shown = pauseShown(run);
    this.pauseButton.hidden = !shown;
    if (!shown) return;
    const paused = this.pauseDeadline !== null;
    const key = paused ? "shot.resume" : "shot.pause";
    if (this.pauseLabel.dataset.i18n !== key) {
      bindText(this.pauseLabel, key);
      this.pauseButton.dataset.i18nTitle = paused ? "shot.resume_title" : "shot.pause_title";
      this.pauseButton.title = t(this.pauseButton.dataset.i18nTitle);
      this.pauseButton.firstChild.replaceWith(icon(paused ? "play" : "pause", 12));
    }
    this.pauseLeft.hidden = !paused;
    if (!paused) {
      this.pauseLeft.textContent = "";
      return;
    }
    const now = performance.now();
    this.pauseLeft.textContent = leftText(this.pauseDeadline, now);
    // Again when the shown second changes; the server's state event ends the pause when the time is up.
    if (this.pauseDeadline > now) this.pauseTimer = setTimeout(() => this.renderPause(), ((this.pauseDeadline - now) % 1000) + 20);
  }

  async togglePause() {
    this.pauseButton.disabled = true;
    try {
      runState.fromResponse(await post("/api/pause", {paused: this.pauseDeadline === null}));
      if (this.hint.classList.contains("error-text")) {
        this.showHint(null);
        this.renderTouch();
      }
    } catch (error) {
      this.showHint(null, errorText(error));
    } finally {
      this.pauseButton.disabled = false;
    }
  }

  onDown(event) {
    if (!this.interactive() || event.button !== 0 || !event.isPrimary) return;
    const start = toImagePoint(this.image.getBoundingClientRect(), {width: this.image.naturalWidth, height: this.image.naturalHeight}, {x: event.clientX, y: event.clientY});
    if (!start) return;
    event.preventDefault();
    this.image.setPointerCapture(event.pointerId);
    this.gesture = {id: event.pointerId, start, x: event.clientX, y: event.clientY, at: event.timeStamp, moved: 0};
  }

  onMove(event) {
    const gesture = this.gesture;
    if (!gesture || event.pointerId !== gesture.id) return;
    event.preventDefault();
    gesture.moved = Math.max(gesture.moved, Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y));
  }

  onUp(event) {
    const gesture = this.gesture;
    if (!gesture || event.pointerId !== gesture.id) return;
    this.gesture = null;
    event.preventDefault();
    gesture.moved = Math.max(gesture.moved, Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y));
    const end = toImagePoint(this.image.getBoundingClientRect(), {width: this.image.naturalWidth, height: this.image.naturalHeight}, {x: event.clientX, y: event.clientY}, true);
    this.act(gestureAction(gesture.start, end, gesture.moved, event.timeStamp - gesture.at), {x: gesture.x, y: gesture.y});
  }

  onCancel(event) {
    if (this.gesture && event.pointerId === this.gesture.id) this.gesture = null;
  }

  back() {
    this.act({action: "key", key: "back"}, null);
  }

  async act(body, point) {
    const reason = blockReason(this.touchState(), body.action !== "key");
    if (reason === "off" || this.acting) return;
    if (reason === "running") {
      this.showHint("shot.hint_running");
      return;
    }
    if (reason === "stale") {
      // Never on an old picture: this click only refreshes it.
      this.showHint("shot.hint_stale");
      this.captureFresh();
      return;
    }
    this.acting = true;
    this.showHint(null);
    if (point) this.showMark(point);
    try {
      await post("/api/touch", body);
    } catch (error) {
      this.showHint(null, errorText(error));
    }
    try {
      await sleep(AFTER_ACTION_MS[0]);
      await this.captureFresh();
    } finally {
      this.acting = false;
    }
    await sleep(AFTER_ACTION_MS[1] - AFTER_ACTION_MS[0]);
    await this.captureFresh();
  }

  // A short-lived ring where the tap or swipe began (displayed coordinates, set through the CSSOM).
  showMark(point) {
    const box = this.frame.getBoundingClientRect();
    this.mark.style.left = `${Math.round(point.x - box.left)}px`;
    this.mark.style.top = `${Math.round(point.y - box.top)}px`;
    this.mark.hidden = false;
    this.mark.classList.remove("show");
    void this.mark.offsetWidth; // restart the animation
    this.mark.classList.add("show");
    clearTimeout(this.markTimer);
    this.markTimer = setTimeout(() => (this.mark.hidden = true), 900);
  }
}

