// 设置: 连接设置, 容器 (only with MAA_WEBUI_CONTAINER), 游戏设置, 定时执行, 性能设置, 软件更新, 界面设置. Every control saves its config path at once
// (debounced, see store.js); server validation errors show next to the control that owns the path.

import {errorText, get, post} from "../api.js";
import {addressPlaceholderKey, presetHelpKey} from "../device.js";
import {clear, h, icon, nextId} from "../dom.js";
import {bindText, formatTime, onLangChange, setLang, t} from "../i18n.js";
import {LogView} from "../log.js";
import {getPath} from "../paths.js";
import {configPatch} from "../schema.js";
import {catalog, config, runState} from "../store.js";
import {toast} from "../ui.js";

const PRESETS = ["ADB", "Waydroid"];
const TOUCH_MODES = ["ADB", "MiniTouch", "MaaTouch", "MaaFwAdb"];
const CLIENT_TYPES = ["Official", "Bilibili", "txwy", "YoStarEN", "YoStarJP", "YoStarKR"];
const UPDATE_TARGETS = ["hot-update", "core", "cli"];
const THEMES = ["system", "light", "dark"];
const SECTIONS = ["connection", "container", "game", "schedule", "performance", "update", "ui"];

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

    this.nav = h("nav", {class: "settings-nav", i18nLabel: "nav.settings"});
    this.content = h("div", {class: "settings-content"});
    this.el = h("section", {class: "view view-settings", dataset: {view: "settings"}}, this.nav, this.content);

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
      if (previous && previous.kind === "update" && previous.state !== "idle" && run.state === "idle") {
        this.loadVersions();
        runState.refresh().catch(() => {});
      }
    });
    runState.on("state", () => {
      this.renderNextTimer();
      this.renderNextUpdate();
      this.renderContainerStop();
      // The container section exists only when the server has one configured.
      if (Boolean(runState.container) !== Boolean(this.content.querySelector("#settings-container"))) this.render();
    });
    onLangChange(() => this.render());
    this.render();
  }

  onShow() {
    if (!this.versions && !this.versionsLoading) this.loadVersions();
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
    for (const key of SECTIONS.filter((section) => section !== "container" || runState.container)) {
      navList.append(h("li", {}, h("a", {href: `#settings-${key}`, class: "nav-link", i18n: `settings.section.${key}`, on: {click: (event) => this.jumpTo(event, key)}})));
    }
    this.nav.append(navList);
    clear(this.content);
    if (!config.doc || !config.doc.connection) return;
    this.content.append(this.connectionSection(), runState.container ? this.containerSection() : "", this.gameSection(), this.scheduleSection(), this.performanceSection(), this.updateSection(), this.uiSection());
    this.content.scrollTop = scroll;
  }

  // Show one section, as its link in the side list does (the first-visit hint of 一键长草 opens 连接设置).
  showSection(key) {
    requestAnimationFrame(() => this.jumpTo(null, key));
  }

  jumpTo(event, key) {
    if (event) event.preventDefault();
    const target = this.content.querySelector(`#settings-${key}`);
    if (!target) return;
    target.scrollIntoView({block: "start", behavior: "smooth"});
    target.querySelector("h2").setAttribute("tabindex", "-1");
    target.querySelector("h2").focus({preventScroll: true});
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
    const refresh = h("button", {type: "button", class: "btn btn-quiet", on: {click: () => this.loadVersions()}}, icon("refresh", 14), h("span", {i18n: "btn.refresh"}));
    this.updateLogBox = h("div", {class: "update-log"});
    if (this.updateLog) this.updateLogBox.append(this.updateLog.el);
    this.renderUpdateButtons();
    this.nextUpdateLine = h("p", {class: "next-timer"});
    this.renderNextUpdate();
    return this.section(
      "update",
      this.versionsBox,
      h("div", {class: "section-actions"}, this.updateButtons, h("span", {class: "spacer"}), refresh),
      h("p", {class: "help", i18n: "update.help"}),
      this.check("updates.auto", "settings.update.auto", "settings.update.auto_help"),
      this.row("updates.interval_hours", "settings.update.interval", this.intervalInput()),
      this.nextUpdateLine,
      this.updateLogBox,
    );
  }

  // The device's Docker container: started before a run, stopped some minutes after (DESIGN 9.2). Which container
  // is set in local.env only; this page never sees its name.
  containerSection() {
    this.containerStopLine = h("p", {class: "next-timer"});
    this.renderContainerStop();
    return this.section(
      "container",
      h("p", {class: "help", i18n: "settings.container.help"}),
      this.check("container.start", "settings.container.start", "settings.container.start_help"),
      this.check("container.stop", "settings.container.stop", "settings.container.stop_help"),
      this.row("container.stop_delay_minutes", "settings.container.delay", this.minutesInput()),
      this.containerStopLine,
    );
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
    const input = h("input", {type: "number", class: "input input-number", id: nextId("set"), min: "1", max: "168", step: "1", value: String(this.value("updates.interval_hours") ?? 4), inputMode: "numeric"});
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
      ["versions.webui", versions.webui],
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
