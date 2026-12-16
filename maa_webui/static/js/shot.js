// Collapsible screenshot panel (GET /api/screenshot.png) in the side column of 一键长草 and 牛杂. Auto-refresh runs
// only while the panel is open, a view with the side column is shown and the browser tab is visible; one request at
// a time. When that becomes true again, a picture older than the interval is replaced at once.

import {errorText} from "./api.js";
import {clear, h, icon, iconButton, nextId} from "./dom.js";
import {bindText} from "./i18n.js";
import {config} from "./store.js";

const INTERVAL_MS = 3000;
const STORAGE_KEY = "maa-webui.screenshot";

function loadPrefs() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY)) || {};
  } catch {
    return {};
  }
}

export class ShotPanel {
  constructor() {
    const prefs = loadPrefs();
    this.open = prefs.open === true;
    this.auto = prefs.auto === true;
    this.active = false;
    this.busy = false;
    this.timer = null;
    this.url = null;
    this.shotAt = 0; // when the last capture started (ms)

    const bodyId = nextId("shot");
    this.toggle = h("button", {type: "button", class: "shot-toggle", attrs: {"aria-expanded": String(this.open), "aria-controls": bodyId}, on: {click: () => this.setOpen(!this.open)}}, icon("right", 14), h("span", {class: "panel-title", i18n: "shot.title"}));
    this.refreshButton = iconButton("refresh", "btn.refresh", () => this.capture());
    const autoId = nextId("shot-auto");
    this.autoBox = h("input", {type: "checkbox", id: autoId, checked: this.auto});
    this.autoBox.addEventListener("change", () => {
      this.auto = this.autoBox.checked;
      this.save();
      this.schedule(true);
    });
    this.image = h("img", {class: "shot-image", alt: "", hidden: true});
    this.message = h("p", {class: "shot-message muted"});
    this.time = h("span", {class: "shot-time muted"});
    this.body = h("div", {class: "shot-body", id: bodyId, hidden: !this.open}, this.image, this.message);
    this.el = h(
      "section",
      {class: ["panel", "shot-panel", this.open && "open"]},
      h("div", {class: "panel-head"}, this.toggle, h("span", {class: "spacer"}), this.time, h("label", {class: "check check-small", htmlFor: autoId}, this.autoBox, h("span", {i18n: "shot.auto"})), this.refreshButton),
      this.body,
    );
    bindText(this.message, "shot.empty");
    document.addEventListener("visibilitychange", () => this.resume());
  }

  save() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({open: this.open, auto: this.auto}));
    } catch {
      // storage may be unavailable; the panel still works
    }
  }

  setOpen(open) {
    this.open = open;
    this.toggle.setAttribute("aria-expanded", String(open));
    this.el.classList.toggle("open", open);
    this.body.hidden = !open;
    this.save();
    if (open && !this.url) this.capture();
    this.schedule(true);
  }

  setActive(active) {
    this.active = active;
    this.resume();
  }

  // Back on a view with the panel, or in a visible tab: take a new picture now if the one shown is old.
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
    return this.open && this.auto && this.active && !document.hidden;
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

  async capture() {
    if (this.busy) return;
    this.busy = true;
    this.shotAt = Date.now();
    this.refreshButton.disabled = true;
    try {
      await config.flush(); // the server reads the saved connection settings
      const response = await fetch(`/api/screenshot.png?ts=${Date.now()}`, {cache: "no-store"});
      if (!response.ok) {
        let text = `HTTP ${response.status}`;
        try {
          const body = await response.json();
          if (body && body.error) text = body.error;
        } catch {
          // not JSON
        }
        throw new Error(text);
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
      this.message.hidden = true;
      const now = new Date();
      this.time.textContent = now.toLocaleTimeString([], {hour12: false});
    } catch (error) {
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
}
