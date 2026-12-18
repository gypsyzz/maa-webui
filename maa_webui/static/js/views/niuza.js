// 牛杂 and 自动战斗: the 牛杂 entries of one page by category (left), tip + options + start (middle). The log on the right is
// the shared panel. A category names its page (DESIGN 6.2); each page saves its selected entry under its own key of
// config.niuza, and each entry's options under config.niuza.options. An entry that shares the list's task (自动肉鸽,
// DESIGN 7.4) shows and edits that task's params while the list has one.

import {ApiError, errorText, get, post} from "../api.js";
import {errorText as copilotError, jobRows} from "../copilot.js";
import {copilotControl} from "../copilotfield.js";
import {clear, h, icon, iconButton} from "../dom.js";
import {Form, fieldsOfTab} from "../form.js";
import {L, bindText, formatTime, onLangChange, t} from "../i18n.js";
import {clone, isObject} from "../paths.js";
import {countOfType, sharedTask} from "../shared.js";
import {catalog, config, queue, runState, taskSchema} from "../store.js";
import {confirmDialog, toast} from "../ui.js";
import {taskLabel} from "./farm.js";

// The key of config.niuza that holds a page's selected entry (SELECTED_KEYS in maa_webui/constants.py).
const SELECTED_KEYS = {niuza: "selected", battle: "selected_battle"};

// 合成数量 of a `build: material_synthesis` entry (DESIGN 7.1): 0 when not set.
function craftCount(entry, options) {
  if (!entry || entry.build !== "material_synthesis" || !isObject(options)) return 0;
  const count = options.count;
  return Number.isInteger(count) && count > 0 ? count : 0;
}

export class NiuzaView {
  constructor(page = "niuza") {
    this.page = page;
    this.selectedKey = SELECTED_KEYS[page];
    this.entries = null;
    this.stale = false;
    this.info = {source: "none", fetched_at: null};
    this.loading = false;
    this.working = new Map(); // entry value -> options object the form edits

    this.list = h("div", {class: "entry-list"});
    this.refreshButton = iconButton("refresh", "niuza.refresh", () => this.load(true));
    this.infoLine = h("p", {class: "niuza-info"});
    // The activity list feeds 牛杂 only.
    const foot = page === "niuza" ? h("div", {class: "entry-foot"}, this.infoLine, this.refreshButton) : null;
    const left = h("section", {class: "col col-entries"}, h("div", {class: "panel entry-panel"}, h("div", {class: "entry-scroll"}, this.list), foot));

    this.detail = h("div", {class: "niuza-detail"});
    this.startButton = h("button", {type: "button", class: "btn btn-start", on: {click: () => this.startOrStop()}});
    // Why Start cannot be pressed: a 抄作业 entry without a 作业 (DESIGN 7.3).
    this.startNote = h("p", {class: "niuza-start-note muted", hidden: true, attrs: {"aria-live": "polite"}});
    const footer = h("div", {class: "niuza-start"}, this.startNote, this.startButton);
    const middle = h("section", {class: "col col-niuza"}, h("div", {class: "panel niuza-panel"}, h("div", {class: "niuza-scroll"}, this.detail), footer));

    this.el = h("section", {class: ["view", "view-niuza", `view-${page}`], dataset: {view: page}}, left, middle);

    config.on("reload", () => {
      this.working.clear();
      this.render();
    });
    // The list's task an entry shares (DESIGN 7.4): the server's list taken (another page saved) shows at once; a
    // change made in 一键长草 shows when this page is shown again (its own edits change the same params in place).
    queue.on("reload", () => {
      if (this.sharesSelected()) this.render();
    });
    queue.on("change", () => {
      if (!this.el.classList.contains("active")) this.stale = true;
    });
    runState.on("run", () => this.renderRun());
    onLangChange(() => this.render());
    this.render();
  }

  onShow() {
    if (!this.entries && !this.loading) this.load(false);
    else if (this.stale) this.render();
    this.stale = false;
  }

  async load(force) {
    this.loading = true;
    this.refreshButton.disabled = true;
    if (!this.entries) bindText(this.infoLine, "msg.loading");
    try {
      const doc = force ? await post("/api/niuza/refresh") : await get("/api/niuza");
      this.entries = (Array.isArray(doc.entries) ? doc.entries : []).filter((entry) => (entry.page || "niuza") === this.page);
      this.info = doc;
      if (force && doc.error) toast(doc.error, "warn");
    } catch (error) {
      toast(errorText(error), "error");
      if (!this.entries) this.entries = [];
    } finally {
      this.loading = false;
      this.refreshButton.disabled = false;
      this.render();
    }
  }

  get selectedValue() {
    return (config.doc.niuza && config.doc.niuza[this.selectedKey]) || "";
  }

  selectedEntry() {
    if (!this.entries) return null;
    return this.entries.find((entry) => entry.value === this.selectedValue) || null;
  }

  select(value) {
    if (value === this.selectedValue) return;
    config.patch({niuza: {[this.selectedKey]: value}});
    this.render(true);
  }

  // The list's task whose params a sharing entry shows, while the list has one (DESIGN 7.4).
  sharedTaskOf(entry) {
    return entry && entry.shared_with_list ? sharedTask(queue.tasks, entry.task_type) : null;
  }

  sharesSelected() {
    const entry = this.selectedEntry();
    return Boolean(entry && entry.shared_with_list);
  }

  // The options object of an entry: the shared task's params, the saved one, or defaults (a task's defaults for `build: task`).
  optionsOf(entry) {
    const task = this.sharedTaskOf(entry);
    if (task) {
      if (!isObject(task.params)) task.params = {};
      return task.params;
    }
    if (!this.working.has(entry.value)) {
      const saved = config.doc.niuza && config.doc.niuza.options ? config.doc.niuza.options[entry.value] : undefined;
      let options;
      if (isObject(saved)) options = clone(saved);
      else if (entry.build === "task") options = clone((taskSchema(entry.task_type) || {}).defaults || {});
      else options = {};
      this.working.set(entry.value, options);
    }
    return this.working.get(entry.value);
  }

  render(focusSelected = false) {
    this.renderList(focusSelected);
    this.renderInfo();
    this.renderDetail();
    this.renderRun();
  }

  renderInfo() {
    clear(this.infoLine);
    if (!this.entries) {
      bindText(this.infoLine, "msg.loading");
      return;
    }
    delete this.infoLine.dataset.i18n;
    const source = this.info.source || "none";
    this.infoLine.append(h("span", {text: t(`niuza.source.${source}`)}));
    if (this.info.fetched_at) this.infoLine.append(h("span", {text: ` · ${formatTime(this.info.fetched_at)}`, title: this.info.fetched_at}));
    if (this.info.error) this.infoLine.append(h("span", {class: "error-text", text: ` · ${this.info.error}`, title: this.info.error}));
  }

  renderList(focusSelected) {
    clear(this.list);
    if (!this.entries) {
      this.list.append(h("p", {class: "empty", i18n: "msg.loading"}));
      return;
    }
    const categories = (catalog.minigames.categories || []).filter((category) => (category.page || "niuza") === this.page);
    const known = new Set(categories.map((category) => category.key));
    const groups = [...categories.map((category) => ({key: category.key, label: L(category.label, category.key)}))];
    for (const entry of this.entries) {
      if (!known.has(entry.category)) {
        known.add(entry.category);
        groups.push({key: entry.category, label: String(entry.category || "")});
      }
    }
    for (const group of groups) {
      const items = this.entries.filter((entry) => entry.category === group.key);
      if (!items.length) continue;
      const ul = h("ul", {class: "entry-group-list"});
      for (const entry of items) ul.append(h("li", {}, this.entryButton(entry)));
      this.list.append(h("section", {class: "entry-group"}, h("h3", {class: "entry-group-title", text: group.label}), ul));
    }
    if (!this.entries.length) this.list.append(h("p", {class: "empty", i18n: "niuza.no_entries"}));
    if (focusSelected) this.list.querySelector(".entry.selected")?.focus();
  }

  entryButton(entry) {
    const selected = entry.value === this.selectedValue;
    const button = h("button", {type: "button", class: ["entry", selected && "selected", !entry.usable && "unusable"], attrs: {"aria-pressed": String(selected)}, title: entry.usable ? entry.value : `${entry.value}\n${entry.reason || ""}`});
    button.append(h("span", {class: "entry-label", text: L(entry.label, entry.value)}));
    if (!entry.usable && entry.reason) button.append(h("span", {class: "entry-reason", text: entry.reason}));
    else if (entry.expire) button.append(h("span", {class: "entry-reason", text: t("niuza.until", {time: formatTime(entry.expire)})}));
    button.addEventListener("click", () => this.select(entry.value));
    return button;
  }

  renderDetail() {
    clear(this.detail);
    const entry = this.selectedEntry();
    if (!entry) {
      this.detail.append(h("p", {class: "empty", i18n: this.entries ? "niuza.pick" : "msg.loading"}));
      return;
    }
    this.detail.append(h("div", {class: "panel-head"}, h("h2", {class: "panel-title", text: L(entry.label, entry.value)}), h("span", {class: "muted type-tag", text: entry.build === "task" ? entry.task_type : entry.value})));
    if (!entry.usable) this.detail.append(h("p", {class: "notice notice-warn"}, icon("warn", 16), h("span", {text: entry.reason || ""})));
    const meta = [];
    if (entry.expire) meta.push(t("niuza.until", {time: formatTime(entry.expire)}));
    if (entry.minimum_required) meta.push(t("niuza.minimum", {version: entry.minimum_required}));
    if (meta.length) this.detail.append(h("p", {class: "muted niuza-meta", text: meta.join(" · ")}));
    // An entry without a tip has no box.
    const tip = L(entry.tip);
    if (tip) this.detail.append(h("div", {class: "tip", text: tip}));

    let allFields = entry.fields || [];
    if (entry.build === "task") allFields = (taskSchema(entry.task_type) || {}).fields || [];
    const shared = this.sharedTaskOf(entry);
    if (entry.shared_with_list) this.detail.append(this.sharedLine(entry, shared));
    // A shared task is saved with the list, as 一键长草 saves it; the other entries with config.niuza.
    const onChange = shared ? () => queue.changed() : () => config.patch({niuza: {options: {[entry.value]: clone(this.optionsOf(entry))}}});
    if (entry.build === "copilot") {
      const rerender = (full) => {
        if (full) this.renderDetail();
        this.renderRun();
      };
      this.detail.append(copilotControl(entry, {options: this.optionsOf(entry), save: onChange, rerender}));
    }
    if (allFields.length) {
      const options = this.optionsOf(entry);
      const general = fieldsOfTab(allFields, "general");
      const advanced = fieldsOfTab(allFields, "advanced");
      const box = h("div", {class: "niuza-options"}, h("h3", {class: "sub-title", i18n: "niuza.options"}));
      if (general.length) box.append(new Form({fields: general, allFields, getParams: () => options, onChange, idPrefix: "nz"}).el);
      if (advanced.length) box.append(h("h3", {class: "sub-title", i18n: "tab.advanced"}), new Form({fields: advanced, allFields, getParams: () => options, onChange, idPrefix: "nz"}).el);
      this.detail.append(box);
    }
  }

  // One quiet line: which task of the list the settings are shared with, or that they are kept here (DESIGN 7.4).
  sharedLine(entry, task) {
    const type = L((taskSchema(entry.task_type) || {}).label, entry.task_type);
    const parts = task ? [t("battle.shared", {name: taskLabel(task)})] : [t("battle.own", {type})];
    const count = countOfType(queue.tasks, entry.task_type);
    if (task && count > 1) parts.push(t("battle.shared_first", {count, type}));
    return h("p", {class: "help form-help niuza-shared", text: parts.join(" ")});
  }

  renderRun() {
    const run = runState.run;
    const idle = run.state === "idle";
    clear(this.startButton);
    this.startButton.append(h("span", {i18n: idle ? "btn.link_start" : run.state === "stopping" ? "state.stopping" : "btn.stop"}));
    this.startButton.classList.toggle("is-stop", !idle);
    const entry = this.selectedEntry();
    const noJob = Boolean(entry && entry.build === "copilot" && entry.usable && !jobRows(this.optionsOf(entry)).rows.length);
    this.startButton.disabled = run.state === "stopping" || (idle && (!(entry && entry.usable) || noJob));
    this.startNote.hidden = !(idle && noJob);
    this.startNote.textContent = idle && noJob ? t("copilot.start_needs_job") : "";
  }

  async startOrStop() {
    if (!runState.idle) {
      await runState.stop();
      return;
    }
    const entry = this.selectedEntry();
    if (!entry || !entry.usable) return;
    const options = clone(this.optionsOf(entry));
    if (entry.spends_currency) {
      const count = craftCount(entry, options);
      const message = count > 0 ? `${t("msg.confirm_spend")}\n\n${t("niuza.confirm_count", {count})}` : t("msg.confirm_spend");
      const ok = await confirmDialog({titleKey: "niuza.confirm_title", message, okKey: "btn.link_start"});
      if (!ok) return;
    }
    this.startButton.disabled = true;
    try {
      // A shared task runs from the list as it is stored: its edits are saved first (DESIGN 7.4).
      if (this.sharedTaskOf(entry) && !(await queue.flush())) return;
      await config.exclusive(async (saved) => {
        if (!saved) return;
        runState.fromResponse(await post("/api/run", {kind: "niuza", value: entry.value, options}));
      });
    } catch (error) {
      // A 抄作业 run refused for its 作业 (a file that could not be downloaded again, a 作业 of another kind) says so in
      // the page's words.
      const words = entry.build === "copilot" && error instanceof ApiError && error.body && error.body.vars ? copilotError(error.body, Object.fromEntries(this.entries.map((item) => [item.value, item.label]))) : errorText(error);
      toast(words, "error");
    } finally {
      this.renderRun();
    }
  }
}
