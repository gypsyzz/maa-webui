// 设置: 连接设置, 容器 (with a device container or docker to choose one), 游戏设置, 定时执行, 性能设置, 软件更新, 界面设置. Every control saves its config path at once
// (debounced, see store.js); server validation errors show next to the control that owns the path. 软件更新 has three
// parts: MAA (versions and maa-cli's update commands), WebUI (its own releases, DESIGN 13) and what both share.

import {errorText, get, post} from "../api.js";
import {addressPlaceholderKey, containerChoices, presetHelpKey} from "../device.js";
import {clear, h, icon, nextId} from "../dom.js";
import {bindText, formatTime, lang as pageLang, onLangChange, setLang, t} from "../i18n.js";
import {LogView} from "../log.js";
import {getPath} from "../paths.js";
import {configPatch} from "../schema.js";
import {about, catalog, config, runState} from "../store.js";
import {toast} from "../ui.js";
import {blockedText, linkUrl, noteBlocks, stepList, topNotice, updateOutcome, whenParts} from "../webui.js";

const PRESETS = ["ADB", "Waydroid"];
const TOUCH_MODES = ["ADB", "MiniTouch", "MaaTouch", "MaaFwAdb"];
const CLIENT_TYPES = ["Official", "Bilibili", "txwy", "YoStarEN", "YoStarJP", "YoStarKR"];
const UPDATE_TARGETS = ["hot-update", "core", "cli"];
const THEMES = ["system", "light", "dark"];

// 容器 is shown with a device container, or with docker to choose one (DESIGN 9.2).
function hasContainerSection() {
  return Boolean(runState.container || runState.containerAvailable);
}
// 软件更新 last, so that scrolling to the end shows it; 关于 right before it.
const SECTIONS = ["connection", "container", "game", "schedule", "performance", "ui", "about", "update"];

// As the server writes it into the page (templates/index.html): app.css reads data-theme, the browser's own controls the meta.
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="color-scheme"]').content = theme === "system" ? "light dark" : theme;
}

export class SettingsView {
  constructor(logStore) {
    this.logStore = logStore;
    this.versions = null;
    this.versionsLoading = false;
    this.testResult = null;
    this.updateLog = null;
    this.startingUpdate = false;
    // The web UI's own updates (DESIGN 13): GET /api/webui, loaded when 设置 is first shown and when the server says
    // something changed; polled only while an update runs, through the restart of the services.
    this.webui = null;
    this.webuiError = "";
    this.webuiLoading = false;
    this.webuiBusy = ""; // "check" or "update" while the request is under way
    this.webuiLost = false; // the server does not answer during an update: it restarts
    this.webuiPoll = null;
    this.webuiLogText = null; // the last update's log, when shown
    // Called with the server's version when it differs from the page's (main.js loads the page again).
    this.onServerVersion = null;

    this.nav = h("nav", {class: "settings-nav", i18nLabel: "nav.settings"});
    this.content = h("div", {class: "settings-content"});
    this.el = h("section", {class: "view view-settings", dataset: {view: "settings"}}, this.nav, this.content);
    // The side list marks the section being read; while the end of the page is in view, what grows there (an update's
    // output, steps and log at the end of 软件更新) stays in view. The content scrolls itself, or on narrow screens the window.
    this.jumped = null;
    this.atEnd = false;
    this.pinned = false; // brought to the end by showUpdate: stays there while the page loads, until the reader does something
    this.frame = 0;
    const scrolled = () => {
      if (!this.frame) this.frame = requestAnimationFrame(() => {
        this.frame = 0;
        if (!this.el.classList.contains("active")) return;
        this.atEnd = this.view().end;
        this.markSection();
      });
    };
    const handled = () => {
      this.jumped = null;
      this.pinned = false;
    };
    for (const target of [this.content, window]) {
      target.addEventListener("scroll", scrolled, {passive: true});
      for (const type of ["wheel", "touchstart", "pointerdown", "keydown"]) target.addEventListener(type, handled, {passive: true});
    }
    this.resizer = new ResizeObserver(() => {
      if ((this.atEnd || this.pinned) && this.el.classList.contains("active")) this.toEnd();
    });

    config.on("reload", () => this.render());
    config.on("saved", (sent) => {
      if (sent.timers || sent.updates || sent.container) runState.refresh().catch(() => {});
      this.clearErrors();
    });
    config.on("failed", (error) => this.showError(error));
    runState.on("run", (run, previous) => {
      this.renderUpdateButtons();
      // An update this page did not start (the automatic one): show its output here too.
      if (run.kind === "update" && run.state !== "idle" && previous && previous.state === "idle" && !this.startingUpdate) this.showUpdateLog(this.logStore.lastSeq);
      // The next automatic update and the last one; the versions come with the `versions` event.
      if (previous && previous.kind === "update" && previous.state !== "idle" && run.state === "idle") runState.refresh().catch(() => {});
    });
    runState.on("state", () => {
      this.renderNextTimer();
      this.renderNextUpdate();
      this.renderLastAuto();
      this.renderContainerStop();
      if (hasContainerSection() !== Boolean(this.content.querySelector("#settings-container"))) this.render();
      else this.renderContainerPicker();
    });
    onLangChange(() => this.render());
    this.render();
  }

  onShow() {
    if (!this.versions && !this.versionsLoading) this.loadVersions();
    if (!this.webui && !this.webuiLoading) this.loadWebui();
    // Where another view was scrolled says nothing about this one.
    this.atEnd = false;
    requestAnimationFrame(() => this.markSection());
  }

  // The MAA installation has changed (an update here or in another instance): versions shown before are loaded again.
  onVersionsChanged() {
    if (this.versions && !this.versionsLoading) this.loadVersions();
  }

  // A new release is known, or an update has ended: the WebUI part, when it has been shown.
  onWebuiChanged() {
    if (this.webui) this.loadWebui();
  }

  // Building blocks ---------------------------------------------------------------------------------------------------

  value(path) {
    return getPath(config.doc, path);
  }

  set(path, value) {
    this.clearError(path);
    config.patch(configPatch(path, value));
  }

  row(path, labelKey, control, helpKey) {
    const id = control.id || (control.id = nextId("set"));
    const label = h("label", {class: "field-label", htmlFor: id, i18n: labelKey});
    return h("div", {class: "field setting", dataset: {configPath: path}}, label, h("div", {class: "field-control"}, control), h("p", {class: "field-error", hidden: true}), helpKey ? h("p", {class: "help", i18n: helpKey}) : null);
  }

  select(path, options) {
    const select = h("select", {class: "input", id: nextId("set")});
    for (const option of options) select.append(h("option", {value: option.value, ...(option.key ? {i18n: option.key} : {text: option.text})}));
    select.value = String(this.value(path));
    select.addEventListener("change", () => this.set(path, select.value));
    return select;
  }

  text(path, placeholderKey) {
    const input = h("input", {type: "text", class: "input", id: nextId("set"), value: this.value(path) ?? "", autocomplete: "off", spellcheck: false});
    if (placeholderKey) {
      input.dataset.i18nPlaceholder = placeholderKey;
      input.placeholder = t(placeholderKey);
    }
    input.addEventListener("input", () => this.set(path, input.value));
    return input;
  }

  check(path, labelKey, helpKey) {
    const id = nextId("set");
    const box = h("input", {type: "checkbox", id, checked: this.value(path) === true});
    box.addEventListener("change", () => this.set(path, box.checked));
    return h("div", {class: "field field-bool setting", dataset: {configPath: path}}, h("label", {class: "check", htmlFor: id}, box, h("span", {i18n: labelKey})), h("p", {class: "field-error", hidden: true}), helpKey ? h("p", {class: "help", i18n: helpKey}) : null);
  }

  section(key, ...children) {
    return h("section", {class: "panel settings-section", id: `settings-${key}`, attrs: {"aria-labelledby": `settings-${key}-title`}}, h("h2", {class: "section-title", id: `settings-${key}-title`, i18n: `settings.section.${key}`}), h("div", {class: "section-body"}, children));
  }

  // Errors next to their control ---------------------------------------------------------------------------------------

  clearError(path) {
    const row = this.content.querySelector(`[data-config-path="${CSS.escape(path)}"] .field-error`);
    if (row) row.hidden = true;
  }

  clearErrors() {
    for (const error of this.content.querySelectorAll(".setting .field-error")) error.hidden = true;
  }

  showError(error) {
    if (!error || !error.field) return;
    // timers.items.3.time -> the timer row; other paths match their control.
    let path = error.field;
    let row = null;
    while (path && !(row = this.content.querySelector(`[data-config-path="${CSS.escape(path)}"]`))) path = path.split(".").slice(0, -1).join(".");
    const target = row && row.querySelector(".field-error");
    if (target) {
      target.textContent = errorText(error);
      target.hidden = false;
    }
  }

  // Rendering --------------------------------------------------------------------------------------------------------

  render() {
    const scroll = this.content.scrollTop;
    clear(this.nav);
    const navList = h("ul");
    for (const key of SECTIONS.filter((section) => section !== "container" || hasContainerSection())) {
      navList.append(h("li", {}, h("a", {href: `#settings-${key}`, class: "nav-link", i18n: `settings.section.${key}`, on: {click: (event) => this.jumpTo(event, key)}})));
    }
    this.nav.append(navList);
    clear(this.content);
    this.containerPicker = null;
    if (!config.doc || !config.doc.connection) return;
    this.content.append(this.connectionSection(), hasContainerSection() ? this.containerSection() : "", this.gameSection(), this.scheduleSection(), this.performanceSection(), this.uiSection(), this.aboutSection(), this.updateSection());
    this.content.scrollTop = scroll;
    this.resizer.disconnect();
    for (const section of this.content.querySelectorAll(".settings-section")) this.resizer.observe(section);
    this.markSection();
  }

  // Where the sections are seen: the content's own box, or below the top bar when the window scrolls (narrow screens).
  view() {
    if (getComputedStyle(this.content).overflowY !== "visible") {
      const box = this.content.getBoundingClientRect();
      return {top: box.top, height: this.content.clientHeight, end: this.content.scrollTop + this.content.clientHeight >= this.content.scrollHeight - 2};
    }
    const top = document.querySelector(".topbar")?.getBoundingClientRect().bottom ?? 0;
    return {top, height: window.innerHeight - top, end: window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2};
  }

  toEnd() {
    if (getComputedStyle(this.content).overflowY !== "visible") this.content.scrollTo({top: this.content.scrollHeight, behavior: "instant"});
    else window.scrollTo({top: document.documentElement.scrollHeight, behavior: "instant"});
  }

  // The section being read: the one jumped to, until the reader scrolls by hand (the last ones are shorter than the
  // window and never reach its top), else the last whose top has passed a third of the view, or the last of all at the end.
  markSection() {
    if (!this.el.classList.contains("active")) return;
    const sections = [...this.content.querySelectorAll(".settings-section")];
    if (!sections.length) return;
    const view = this.view();
    let current = this.jumped && this.content.querySelector(`#settings-${this.jumped}`) ? `settings-${this.jumped}` : null;
    if (!current) current = (view.end ? sections.at(-1) : sections.filter((section) => section.getBoundingClientRect().top <= view.top + view.height / 3).at(-1) || sections[0]).id;
    for (const link of this.nav.querySelectorAll(".nav-link")) {
      if (link.getAttribute("href") === `#${current}`) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    }
  }

  // Show one section, as its link in the side list does (the first-visit hint of 一键长草 opens 连接设置).
  showSection(key) {
    requestAnimationFrame(() => this.jumpTo(null, key));
  }

  // What the label in the top row is about: the web UI's part with its update button, the last of the page, which then
  // stays in view while it loads or grows; a failed automatic MAA update: 软件更新 from its top, with that result and MAA.
  showUpdate() {
    const notice = topNotice({webui_latest: runState.webuiLatest, maa_update_failed: runState.maaUpdateFailed});
    if (notice && notice.kind !== "webui") return this.showSection("update");
    requestAnimationFrame(() => {
      this.jumped = "update";
      this.pinned = true;
      this.toEnd();
      const title = this.content.querySelector("#update-part-webui");
      if (title) {
        title.setAttribute("tabindex", "-1");
        title.focus({preventScroll: true});
      }
      this.markSection();
    });
  }

  jumpTo(event, key) {
    if (event) event.preventDefault();
    const target = this.content.querySelector(`#settings-${key}`);
    if (!target) return;
    this.jumped = key;
    this.pinned = false;
    target.scrollIntoView({block: "start", behavior: "smooth"});
    target.querySelector("h2").setAttribute("tabindex", "-1");
    target.querySelector("h2").focus({preventScroll: true});
    this.markSection();
  }

  connectionSection() {
    const presets = this.select("connection.preset", PRESETS.map((value) => ({value, text: value})));
    const touch = this.select("instance_options.touch_mode", TOUCH_MODES.map((value) => ({value, key: `touch_mode.${value}`})));
    this.testButton = h("button", {type: "button", class: "btn", on: {click: () => this.testConnection()}}, icon("check", 14), h("span", {i18n: "btn.test_connection"}));
    this.testBox = h("div", {class: "test-result", attrs: {"aria-live": "polite"}});
    this.renderTest();
    // With the preset Waydroid the address may stay empty (DESIGN 9.5): another placeholder and help line.
    const presetRow = this.row("connection.preset", "settings.connection.preset", presets, "settings.connection.preset_help");
    const address = this.text("connection.address", "settings.connection.address_placeholder");
    const follow = () => {
      address.dataset.i18nPlaceholder = addressPlaceholderKey(presets.value);
      address.placeholder = t(address.dataset.i18nPlaceholder);
      bindText(presetRow.querySelector(".help"), presetHelpKey(presets.value));
    };
    presets.addEventListener("change", follow);
    follow();
    return this.section(
      "connection",
      presetRow,
      this.row("connection.address", "settings.connection.address", address),
      this.row("connection.adb_path", "settings.connection.adb_path", this.text("connection.adb_path")),
      this.row("connection.config", "settings.connection.config", this.text("connection.config", "settings.connection.config_placeholder"), "settings.connection.config_help"),
      this.row("instance_options.touch_mode", "settings.connection.touch_mode", touch),
      this.check("instance_options.adb_lite_enabled", "settings.connection.adb_lite", "settings.connection.adb_lite_help"),
      this.check("instance_options.kill_adb_on_exit", "settings.connection.kill_adb_on_exit"),
      this.check("instance_options.deployment_with_pause", "settings.connection.deployment_with_pause"),
      h("div", {class: "section-actions"}, this.testButton),
      this.testBox,
    );
  }

  async testConnection() {
    this.testButton.disabled = true;
    this.testResult = {running: true};
    this.renderTest();
    try {
      if (!(await config.flush())) {
        this.testResult = null;
        return;
      }
      this.testResult = await post("/api/connection/test");
    } catch (error) {
      this.testResult = {ok: false, steps: [], error: errorText(error)};
    } finally {
      this.testButton.disabled = false;
      this.renderTest();
    }
  }

  renderTest() {
    if (!this.testBox) return;
    clear(this.testBox);
    const result = this.testResult;
    if (!result) return;
    if (result.running) {
      this.testBox.append(h("p", {class: "muted", i18n: "settings.connection.testing"}));
      return;
    }
    const list = h("ol", {class: "steps"});
    for (const step of result.steps || []) {
      const name = t(`conn.step.${step.name}`);
      list.append(h("li", {class: ["step", step.ok ? "ok" : "bad"]}, icon(step.ok ? "check" : "x", 14), h("span", {class: "step-name", text: name === `conn.step.${step.name}` ? step.name : name}), h("span", {class: "step-detail", text: step.detail || ""})));
    }
    this.testBox.append(h("p", {class: ["test-summary", result.ok ? "ok" : "bad"], i18n: result.ok ? "settings.connection.test_ok" : "settings.connection.test_failed"}), list);
    if (result.error) this.testBox.append(h("p", {class: "error-text", text: result.error}));
  }

  gameSection() {
    const client = this.select("client_type", CLIENT_TYPES.map((value) => ({value, key: `client_type.${value}`})));
    return this.section("game", this.row("client_type", "settings.game.client_type", client, "settings.game.client_type_help"));
  }

  scheduleSection() {
    const items = (config.doc.timers && config.doc.timers.items) || [];
    const grid = h("div", {class: "timer-grid"});
    const pad = (number) => String(number).padStart(2, "0");
    // Hour and minute pickers (24 h, like the GUI) rather than <input type=time>, whose format follows the OS locale.
    const picker = (count, value, labelKey, n) => {
      const select = h("select", {class: "input input-hm", attrs: {"aria-label": t(labelKey, {n})}});
      for (let number = 0; number < count; number++) select.append(h("option", {value: pad(number), text: pad(number)}));
      select.value = value;
      return select;
    };
    items.forEach((item, index) => {
      const id = nextId("timer");
      const box = h("input", {type: "checkbox", id, checked: item.enabled === true});
      const [hh, mm] = /^\d{2}:\d{2}$/.test(item.time) ? item.time.split(":") : ["00", "00"];
      const hour = picker(24, hh, "settings.schedule.hour_n", index + 1);
      const minute = picker(60, mm, "settings.schedule.minute_n", index + 1);
      const update = () => {
        const list = structuredClone(config.doc.timers.items);
        list[index] = {enabled: box.checked, time: `${hour.value}:${minute.value}`};
        this.set("timers.items", list);
      };
      box.addEventListener("change", update);
      hour.addEventListener("change", update);
      minute.addEventListener("change", update);
      const label = h("label", {class: "check", htmlFor: id}, box, h("span", {}));
      bindText(label.lastChild, "settings.schedule.timer_n", {n: index + 1});
      const time = h("div", {class: ["timer-time", !item.enabled && "off"]}, hour, h("span", {text: ":", attrs: {"aria-hidden": "true"}}), minute);
      box.addEventListener("change", () => time.classList.toggle("off", !box.checked));
      grid.append(h("div", {class: "timer-row setting", dataset: {configPath: `timers.items.${index}`}}, label, time, h("p", {class: "field-error", hidden: true})));
    });
    this.nextTimerLine = h("p", {class: "next-timer"});
    this.renderNextTimer();
    return this.section(
      "schedule",
      this.check("timers.force", "settings.schedule.force", "settings.schedule.force_help"),
      h("div", {class: "setting", dataset: {configPath: "timers.items"}}, grid, h("p", {class: "field-error", hidden: true})),
      this.nextTimerLine,
      h("p", {class: "help", i18n: "settings.schedule.no_coordination"}),
    );
  }

  renderNextTimer() {
    if (!this.nextTimerLine) return;
    // The timer switch in the top bar (DESIGN 12.4): off, the times below are kept but nothing starts at them.
    const off = runState.enabled === false;
    const next = runState.nextTimer;
    this.nextTimerLine.classList.toggle("timers-off", off);
    if (off) bindText(this.nextTimerLine, "settings.schedule.timers_off");
    else bindText(this.nextTimerLine, next ? "settings.schedule.next" : "settings.schedule.next_none", next ? {time: formatTime(next)} : null);
  }

  performanceSection() {
    const gpu = this.value("static_options.gpu_ocr");
    const gpuId = nextId("gpu");
    const gpuBox = h("input", {type: "checkbox", id: gpuId, checked: gpu !== null && gpu !== undefined});
    const index = h("input", {type: "number", class: "input input-number", min: "0", step: "1", value: gpu === null || gpu === undefined ? "0" : String(gpu), id: nextId("gpu-index"), disabled: gpu === null || gpu === undefined});
    const update = () => {
      index.disabled = !gpuBox.checked;
      if (!gpuBox.checked) {
        this.set("static_options.gpu_ocr", null);
        return;
      }
      const number = Number(index.value);
      if (Number.isInteger(number) && number >= 0) {
        index.setAttribute("aria-invalid", "false");
        this.set("static_options.gpu_ocr", number);
      } else {
        index.setAttribute("aria-invalid", "true");
      }
    };
    gpuBox.addEventListener("change", update);
    index.addEventListener("input", update);
    const gpuRow = h(
      "div",
      {class: "field field-bool setting", dataset: {configPath: "static_options.gpu_ocr"}},
      h("label", {class: "check", htmlFor: gpuId}, gpuBox, h("span", {i18n: "settings.performance.gpu"})),
      h("div", {class: "inline-field"}, h("label", {htmlFor: index.id, i18n: "settings.performance.gpu_index"}), index),
      h("p", {class: "field-error", hidden: true}),
      h("p", {class: "help", i18n: "settings.performance.gpu_help"}),
    );
    return this.section("performance", gpuRow);
  }

  updateSection() {
    this.versionsBox = h("div", {class: "versions"});
    this.renderVersions();
    this.updateButtons = UPDATE_TARGETS.map((target) => h("button", {type: "button", class: "btn", dataset: {target}, i18n: `update.${target}`, on: {click: () => this.startUpdate(target)}}));
    this.updateLogBox = h("div", {class: "update-log"});
    if (this.updateLog) this.updateLogBox.append(this.updateLog.el);
    this.renderUpdateButtons();
    this.webuiBox = h("div", {class: "webui-update"});
    this.renderWebui();
    this.nextUpdateLine = h("p", {class: "next-timer"});
    this.renderNextUpdate();
    this.lastAutoLine = h("p", {class: "last-auto"});
    this.renderLastAuto();
    return this.section(
      "update",
      this.part(
        "common",
        this.check("updates.auto", "settings.update.auto", "settings.update.auto_help"),
        this.row("updates.interval_hours", "settings.update.interval", this.intervalInput()),
        this.nextUpdateLine,
        this.lastAutoLine,
      ),
      // With the output of MAA's updates, by hand or automatic, right below their buttons.
      this.part("maa", this.versionsBox, h("div", {class: "section-actions"}, this.updateButtons, h("span", {class: "spacer"}), this.changelogLink("maa")), h("p", {class: "help", i18n: "update.help"}), this.updateLogBox),
      this.part("webui", this.webuiBox),
    );
  }

  // 更新日志 of MAA or of the web UI (GET /api/about); nothing when the links could not be loaded.
  changelogLink(key) {
    const url = about.changelog && about.changelog[key];
    return url ? this.externalLink("update.changelog", url) : null;
  }

  externalLink(labelKey, url) {
    return h("a", {class: "external-link", href: url, target: "_blank", rel: "noopener noreferrer", i18n: labelKey});
  }

  // 关于: the version and the links of this project and of MAA (DESIGN 11). MAA's own support channels are left out.
  aboutSection() {
    const group = (key, links) => {
      const id = `about-group-${key}`;
      const list = h("ul", {class: "link-list"}, (links || []).map((link) => h("li", {}, this.externalLink(`about.link.${link.key}`, linkUrl(link.url, pageLang())))));
      return h("div", {class: "link-group", attrs: {role: "group", "aria-labelledby": id}}, h("h3", {class: "part-title", id, i18n: `about.group.${key}`}), list);
    };
    return this.section("about", h("p", {class: "about-name", text: `MAA WebUI ${about.version || runState.version}`}), h("p", {class: "help", i18n: "about.text"}), group("project", about.project), group("maa", about.maa));
  }

  // One part of 软件更新, with a heading of its own.
  part(key, ...children) {
    const id = `update-part-${key}`;
    return h("div", {class: "update-part", attrs: {role: "group", "aria-labelledby": id}}, h("h3", {class: "part-title", id, i18n: `update.part.${key}`}), children);
  }

  // The device's Docker container: chosen from the Android containers docker finds, started before a run, stopped some
  // minutes after (DESIGN 9.2). The list is asked for when the section is drawn and when the select gets the focus.
  containerSection() {
    this.containerStopLine = h("p", {class: "next-timer"});
    this.renderContainerStop();
    const select = h("select", {class: "input", id: nextId("set"), disabled: true});
    const problem = h("p", {class: "field-note", hidden: true});
    const name = this.row("container.name", "settings.container.name", select);
    name.append(problem);
    const rows = [
      this.check("container.start", "settings.container.start", "settings.container.start_help"),
      this.check("container.stop", "settings.container.stop", "settings.container.stop_help"),
      this.row("container.stop_delay_minutes", "settings.container.delay", this.minutesInput()),
    ];
    this.containerPicker = {select, problem, rows, answer: null, failed: false, loading: false};
    select.addEventListener("change", () => {
      this.set("container.name", select.value);
      this.renderContainerPicker();
    });
    select.addEventListener("focus", () => this.loadContainers());
    this.renderContainerPicker();
    this.loadContainers();
    return this.section("container", name, ...rows, this.containerStopLine);
  }

  async loadContainers() {
    const picker = this.containerPicker;
    if (!picker || picker.loading) return;
    picker.loading = true;
    try {
      picker.answer = await get("/api/containers");
      picker.failed = false;
    } catch {
      picker.failed = !picker.answer;
    } finally {
      picker.loading = false;
    }
    if (this.containerPicker === picker) this.renderContainerPicker();
  }

  // The select's options (rebuilt only when they change, so an open list is left alone), the line under it, and the
  // rows below it, which need a container.
  renderContainerPicker() {
    const picker = this.containerPicker;
    if (!picker) return;
    const choices = containerChoices(picker.answer, this.value("container.name"), t);
    const options = [...picker.select.options];
    if (options.length !== choices.options.length || choices.options.some((option, index) => options[index].value !== option.value || options[index].textContent !== option.label)) {
      picker.select.replaceChildren(...choices.options.map((option) => h("option", {value: option.value, text: option.label})));
    }
    picker.select.value = choices.selected;
    picker.select.disabled = !picker.answer;
    const problem = choices.problem || (picker.failed ? "settings.container.problem.failed" : null);
    picker.problem.hidden = !problem;
    if (problem) bindText(picker.problem, problem);
    const chosen = choices.known ? choices.selected !== "" : Boolean(runState.container);
    for (const row of picker.rows) for (const control of row.querySelectorAll("input, select")) control.disabled = !chosen;
  }

  // Whole minutes from 1 to 120; other input is marked and not saved.
  minutesInput() {
    const input = h("input", {type: "number", class: "input input-number", id: nextId("set"), min: "1", max: "120", step: "1", value: String(this.value("container.stop_delay_minutes") ?? 6), inputMode: "numeric"});
    input.addEventListener("input", () => {
      const minutes = Number(input.value);
      const ok = /^\s*\d+\s*$/.test(input.value) && minutes >= 1 && minutes <= 120;
      input.setAttribute("aria-invalid", String(!ok));
      if (ok) this.set("container.stop_delay_minutes", minutes);
    });
    return input;
  }

  renderContainerStop() {
    if (!this.containerStopLine) return;
    const when = runState.container && runState.container.stop_at;
    this.containerStopLine.hidden = !when;
    if (when) bindText(this.containerStopLine, "settings.container.stop_at", {time: formatTime(when)});
  }

  // Whole hours from 1 to 168; other input is marked and not saved.
  intervalInput() {
    const input = h("input", {type: "number", class: "input input-number", id: nextId("set"), min: "1", max: "168", step: "1", value: String(this.value("updates.interval_hours") ?? 24), inputMode: "numeric"});
    input.addEventListener("input", () => {
      const hours = Number(input.value);
      const ok = /^\s*\d+\s*$/.test(input.value) && hours >= 1 && hours <= 168;
      input.setAttribute("aria-invalid", String(!ok));
      if (ok) this.set("updates.interval_hours", hours);
    });
    return input;
  }

  renderNextUpdate() {
    if (!this.nextUpdateLine) return;
    const next = runState.nextUpdate;
    this.nextUpdateLine.hidden = !next;
    if (next) bindText(this.nextUpdateLine, "settings.update.next", {time: formatTime(next)});
  }

  // 上次自动更新：今天 20:07，成功 (DESIGN 10), with its lines when they are still in this server's log.
  renderLastAuto() {
    if (!this.lastAutoLine) return;
    const last = runState.lastAutoUpdate;
    const when = last && whenParts(last.at);
    this.lastAutoLine.hidden = !when;
    clear(this.lastAutoLine);
    if (!when) return;
    const result = t(last.ok ? "settings.update.last_ok" : "settings.update.last_failed");
    this.lastAutoLine.append(h("span", {text: t("settings.update.last_auto", {when: t(`when.${when.day}`, {time: when.time, date: when.date}), result})}));
    if (Number.isInteger(last.log_seq)) {
      const view = h("button", {type: "button", class: "btn btn-small btn-quiet", i18n: "settings.update.view_log", on: {click: () => {
        this.showUpdateLog(last.log_seq);
        this.updateLog.el.scrollIntoView({block: "nearest", behavior: "smooth"});
      }}});
      this.lastAutoLine.append(" ", view);
    }
  }

  showUpdateLog(since) {
    if (!this.updateLogBox) return;
    if (this.updateLog) this.updateLog.destroy();
    this.updateLog = new LogView(this.logStore, {titleKey: "update.log_title", sinceSeq: since, compact: true});
    this.updateLogBox.replaceChildren(this.updateLog.el);
  }

  async loadVersions() {
    this.versionsLoading = true;
    this.renderVersions();
    try {
      this.versions = await get("/api/versions");
    } catch (error) {
      this.versions = {error: errorText(error)};
    } finally {
      this.versionsLoading = false;
      this.renderVersions();
    }
  }

  renderVersions() {
    if (!this.versionsBox) return;
    clear(this.versionsBox);
    const versions = this.versions;
    if (!versions) {
      this.versionsBox.append(h("p", {class: "muted", i18n: "msg.loading"}));
      return;
    }
    if (versions.error) {
      this.versionsBox.append(h("p", {class: "error-text", text: versions.error}));
      return;
    }
    const resource = versions.resource || {};
    const rows = [
      ["versions.maa_cli", versions.maa_cli],
      ["versions.maa_core", versions.maa_core],
      ["versions.resource_date", resource.last_updated],
      ["versions.activity", resource.activity],
    ];
    const table = h("dl", {class: "version-list"});
    for (const [key, value] of rows) table.append(h("dt", {i18n: key}), h("dd", {text: value || "—"}));
    this.versionsBox.append(table);
    const notes = [...(versions.notes || []), ...(catalog.problems || []).map((problem) => `catalog: ${problem}`)];
    if (notes.length) {
      const list = h("ul", {class: "notes"});
      for (const note of notes) list.append(h("li", {text: note}));
      this.versionsBox.append(h("div", {class: "notice notice-warn"}, icon("warn", 16), list));
    }
    if (this.versionsLoading) this.versionsBox.append(h("p", {class: "muted", i18n: "msg.loading"}));
  }

  renderUpdateButtons() {
    for (const button of this.updateButtons || []) button.disabled = !runState.idle;
    // The web UI's update button follows the run state too.
    if (this.webui && this.webuiBox) this.renderWebui();
  }

  async startUpdate(target) {
    if (!runState.idle) return;
    for (const button of this.updateButtons) button.disabled = true;
    const since = this.logStore.lastSeq;
    this.startingUpdate = true;
    try {
      const run = await post("/api/update", {target});
      this.showUpdateLog(since);
      runState.fromResponse(run);
      this.updateLog.el.scrollIntoView({block: "nearest", behavior: "smooth"});
    } catch (error) {
      toast(errorText(error), "error");
    } finally {
      this.startingUpdate = false;
      this.renderUpdateButtons();
    }
  }

  // The WebUI part ---------------------------------------------------------------------------------------------------------

  async loadWebui() {
    if (this.webuiLoading) return;
    this.webuiLoading = true;
    try {
      this.webui = await get("/api/webui");
      this.webuiError = "";
      this.webuiLost = false;
      // A log that is shown follows the update while it runs.
      if (this.webuiLogText !== null && this.webui.update && this.webui.update.status === "running") this.webuiLogText = (await get("/api/webui/log")).text || "";
      if (this.onServerVersion) this.onServerVersion(this.webui.version);
    } catch (error) {
      // During an update the server goes away for a moment: it restarts. Otherwise the error is shown.
      if (this.webuiRunning()) this.webuiLost = true;
      else this.webuiError = errorText(error);
    } finally {
      this.webuiLoading = false;
      this.renderWebui();
      this.schedulePoll();
    }
  }

  webuiRunning() {
    return this.webuiBusy === "update" || this.webuiLost || Boolean(this.webui && this.webui.update && this.webui.update.status === "running");
  }

  schedulePoll() {
    clearTimeout(this.webuiPoll);
    this.webuiPoll = this.webuiRunning() ? setTimeout(() => this.loadWebui(), 1500) : null;
  }

  async checkWebui() {
    this.webuiBusy = "check";
    this.renderWebui();
    try {
      this.webui = await post("/api/webui/check");
      this.webuiError = "";
    } catch (error) {
      toast(errorText(error), "error");
    } finally {
      this.webuiBusy = "";
      this.renderWebui();
    }
  }

  async startWebuiUpdate(version) {
    this.webuiBusy = "update";
    this.webuiLogText = null;
    this.renderWebui();
    try {
      this.webui = await post("/api/webui/update", {version});
    } catch (error) {
      if (error.status !== 0) toast(errorText(error), "error");
    } finally {
      this.webuiBusy = "";
      this.renderWebui();
      this.schedulePoll();
    }
  }

  async toggleWebuiLog() {
    if (this.webuiLogText !== null) {
      this.webuiLogText = null;
      this.renderWebui();
      return;
    }
    try {
      this.webuiLogText = (await get("/api/webui/log")).text || "";
    } catch (error) {
      toast(errorText(error), "error");
    }
    this.renderWebui();
  }

  renderWebui() {
    if (!this.webuiBox) return;
    // The update's log keeps its place, or its end when that was in view.
    const shown = this.webuiBox.querySelector(".webui-log");
    this.webuiLogAtEnd = !shown || shown.scrollTop + shown.clientHeight >= shown.scrollHeight - 2;
    this.webuiLogTop = shown ? shown.scrollTop : 0;
    clear(this.webuiBox);
    const info = this.webui;
    if (!info) {
      this.webuiBox.append(this.webuiError ? h("p", {class: "error-text", text: this.webuiError}) : h("p", {class: "muted", i18n: "msg.loading"}));
      return;
    }
    const release = info.release;
    const date = (iso) => (iso ? formatTime(iso).slice(0, 10) : "");
    let latest = t(info.checked_at ? "webui.no_release" : "webui.not_checked");
    if (release) latest = release.published_at ? t("webui.latest_value", {version: release.version, date: date(release.published_at)}) : release.version;
    const latestValue = h("dd", {text: latest});
    if (release && !info.newer) latestValue.append(h("span", {class: "muted", text: ` · ${t("webui.up_to_date")}`}));
    const list = h("dl", {class: "version-list"}, h("dt", {i18n: "webui.current"}), h("dd", {text: info.version}), h("dt", {i18n: "webui.latest"}), latestValue, h("dt", {i18n: "webui.checked_at"}), h("dd", {text: info.checked_at ? formatTime(info.checked_at) : "—"}));
    this.webuiBox.append(list);
    if (info.error) {
      const text = info.error.code === "rate_limited" ? t("webui.rate_limited") : t("webui.check_failed", {text: info.error.text});
      this.webuiBox.append(h("p", {class: "muted quiet-error", text}));
    }
    if (info.newer && release) this.webuiBox.append(this.releaseNotes(release));
    const running = this.webuiRunning();
    const eligible = info.eligible;
    const actions = h("div", {class: "section-actions"});
    if (info.newer) {
      const install = h("button", {type: "button", class: "btn btn-primary", text: t("webui.update_to", {version: info.newer}), on: {click: () => this.startWebuiUpdate(info.newer)}});
      install.disabled = running || Boolean(this.webuiBusy) || !runState.idle || !(eligible && eligible.ok);
      actions.append(install);
    }
    const check = h("button", {type: "button", class: "btn", on: {click: () => this.checkWebui()}}, icon("refresh", 14), h("span", {i18n: this.webuiBusy === "check" ? "webui.checking" : "webui.check"}));
    check.disabled = Boolean(this.webuiBusy) || running || !info.enabled;
    actions.append(check, h("span", {class: "spacer"}), this.changelogLink("webui"));
    this.webuiBox.append(actions);
    const blocked = info.newer && !running ? blockedText(eligible) : null;
    if (blocked) {
      const why = h("div", {class: "webui-blocked"}, h("p", {class: "help", text: t(blocked.key, blocked.vars)}));
      if (eligible.commands && eligible.commands.length) why.append(h("pre", {class: "commands"}, h("code", {text: eligible.commands.join("\n")})));
      this.webuiBox.append(why);
    }
    this.webuiBox.append(this.updateResult(info));
    this.webuiBox.append(h("p", {class: "help", i18n: "webui.help"}));
  }

  // 更新内容: the release's notes as text, with line breaks and simple list lines; never as HTML.
  releaseNotes(release) {
    const box = h("div", {class: "release-notes"}, h("h4", {class: "notes-title", i18n: "webui.whats_new"}));
    for (const block of noteBlocks(release.notes)) {
      if (block.kind === "heading") box.append(h("p", {class: "notes-heading", text: block.text}));
      else if (block.kind === "list") box.append(h("ul", {}, block.items.map((item) => h("li", {text: item}))));
      else box.append(h("p", {}, block.lines.flatMap((line, index) => (index ? [h("br"), line] : [line]))));
    }
    if (release.url) box.append(h("a", {class: "notes-link", href: release.url, target: "_blank", rel: "noopener noreferrer", i18n: "webui.view_release"}));
    return box;
  }

  // The update under way or the last one: its steps, how it ended, and its log.
  updateResult(info) {
    const outcome = updateOutcome(info.update);
    const box = h("div", {class: "webui-result", attrs: {"aria-live": "polite"}});
    if (outcome.kind === "none" && this.webuiBusy !== "update") return box;
    if (outcome.kind === "running" || this.webuiBusy === "update") {
      box.append(h("p", {class: "test-summary", text: t("webui.running", {version: outcome.to || (info.newer ?? "")})}));
      if (this.webuiLost) box.append(h("p", {class: "muted", i18n: "webui.restarting"}));
    } else if (outcome.kind === "done") {
      box.append(h("p", {class: "test-summary ok", text: outcome.at ? t("webui.done_at", {version: outcome.to, time: formatTime(outcome.at)}) : t("webui.done", {version: outcome.to})}));
    } else {
      const key = outcome.kind === "back" ? "webui.back" : "webui.failed";
      box.append(h("p", {class: "test-summary bad", text: t(key, {version: outcome.to, from: outcome.from, reason: outcome.reason})}));
      if (outcome.problems.length) box.append(h("p", {class: "error-text", i18n: "webui.rollback_problems"}), h("ul", {class: "notes"}, outcome.problems.map((problem) => h("li", {text: problem}))));
    }
    if (outcome.kind !== "done") {
      const icons = {done: "check", failed: "x", running: "refresh", pending: "clock", skipped: "check"};
      const steps = h("ol", {class: "steps update-steps"});
      for (const step of stepList(info.update)) {
        steps.append(h("li", {class: ["step", step.state === "done" && "ok", step.state === "failed" && "bad", `step-${step.state}`]}, icon(icons[step.state], 14), h("span", {class: "step-name", i18n: `webui.step.${step.name}`}), h("span", {class: "step-detail", text: step.state === "skipped" ? t("webui.step.skipped") : ""})));
      }
      if (steps.childElementCount) box.append(steps);
    }
    if (outcome.kind !== "none") {
      box.append(h("div", {class: "section-actions"}, h("button", {type: "button", class: "btn btn-small btn-quiet", i18n: this.webuiLogText === null ? "webui.show_log" : "webui.hide_log", on: {click: () => this.toggleWebuiLog()}})));
      if (this.webuiLogText !== null) {
        const log = h("pre", {class: "webui-log", tabIndex: 0, text: this.webuiLogText || t("webui.log_empty")});
        box.append(log);
        requestAnimationFrame(() => (log.scrollTop = this.webuiLogAtEnd ? log.scrollHeight : this.webuiLogTop));
      }
    }
    return box;
  }

  uiSection() {
    const select = h("select", {class: "input", id: nextId("lang")});
    select.append(h("option", {value: "zh", text: "简体中文"}), h("option", {value: "en", text: "English"}));
    select.value = config.doc.ui && config.doc.ui.lang === "en" ? "en" : "zh";
    select.addEventListener("change", () => {
      const lang = select.value;
      config.patch({ui: {lang}});
      // A ?lang= in the address would override the saved choice on the next load.
      const url = new URL(location.href);
      if (url.searchParams.has("lang")) {
        url.searchParams.delete("lang");
        history.replaceState(history.state, "", url);
      }
      setLang(lang);
      this.content.querySelector("#settings-ui select")?.focus();
    });
    const theme = this.select("ui.theme", THEMES.map((value) => ({value, key: `settings.ui.theme.${value}`})));
    theme.addEventListener("change", () => applyTheme(theme.value));
    return this.section("ui", this.row("ui.lang", "settings.ui.lang", select), this.row("ui.theme", "settings.ui.theme", theme));
  }
}
