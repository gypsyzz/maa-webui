// 牛杂: entries by category (left), tip + options + start (middle). The log on the right is the shared panel.
// The selected entry and each entry's options are saved to config.niuza.

import {ApiError, errorText, get, post} from "../api.js";
import {errorText as copilotError, jobRows} from "../copilot.js";
import {copilotControl} from "../copilotfield.js";
import {clear, h, icon, iconButton} from "../dom.js";
import {Form, fieldsOfTab} from "../form.js";
import {L, bindText, formatTime, onLangChange, t} from "../i18n.js";
import {clone, isObject} from "../paths.js";
import {catalog, config, runState, taskSchema} from "../store.js";
import {confirmDialog, toast} from "../ui.js";

// 合成数量 of a `build: material_synthesis` entry (DESIGN 7.1): 0 when not set.
function craftCount(entry, options) {
  if (!entry || entry.build !== "material_synthesis" || !isObject(options)) return 0;
  const count = options.count;
  return Number.isInteger(count) && count > 0 ? count : 0;
}

export class NiuzaView {
  constructor() {
    this.entries = null;
    this.info = {source: "none", fetched_at: null};
    this.loading = false;
    this.working = new Map(); // entry value -> options object the form edits

    this.list = h("div", {class: "entry-list"});
    this.refreshButton = iconButton("refresh", "niuza.refresh", () => this.load(true));
    this.infoLine = h("p", {class: "niuza-info"});
    const left = h("section", {class: "col col-entries"}, h("div", {class: "panel entry-panel"}, h("div", {class: "entry-scroll"}, this.list), h("div", {class: "entry-foot"}, this.infoLine, this.refreshButton)));

    this.detail = h("div", {class: "niuza-detail"});
    this.startButton = h("button", {type: "button", class: "btn btn-start", on: {click: () => this.startOrStop()}});
    // Why Start cannot be pressed: a 抄作业 entry without a 作业 (DESIGN 7.3).
    this.startNote = h("p", {class: "niuza-start-note muted", hidden: true, attrs: {"aria-live": "polite"}});
    const footer = h("div", {class: "niuza-start"}, this.startNote, this.startButton);
    const middle = h("section", {class: "col col-niuza"}, h("div", {class: "panel niuza-panel"}, h("div", {class: "niuza-scroll"}, this.detail), footer));

    this.el = h("section", {class: "view view-niuza", dataset: {view: "niuza"}}, left, middle);

    config.on("reload", () => {
      this.working.clear();
      this.render();
    });
    runState.on("run", () => this.renderRun());
    onLangChange(() => this.render());
    this.render();
  }

  onShow() {
    if (!this.entries && !this.loading) this.load(false);
  }

  async load(force) {
    this.loading = true;
    this.refreshButton.disabled = true;
    if (!this.entries) bindText(this.infoLine, "msg.loading");
    try {
      const doc = force ? await post("/api/niuza/refresh") : await get("/api/niuza");
      this.entries = Array.isArray(doc.entries) ? doc.entries : [];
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
    return (config.doc.niuza && config.doc.niuza.selected) || "";
  }

  selectedEntry() {
    if (!this.entries) return null;
    return this.entries.find((entry) => entry.value === this.selectedValue) || null;
  }

  select(value) {
    if (value === this.selectedValue) return;
    config.patch({niuza: {selected: value}});
    this.render(true);
  }

  // The options object of an entry: saved one, or defaults (a task's defaults for `build: task`).
  optionsOf(entry) {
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
    const categories = catalog.minigames.categories || [];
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
    const tip = L(entry.tip);
    this.detail.append(h("div", {class: "tip", text: tip || t("niuza.no_tip")}));

    let allFields = entry.fields || [];
    if (entry.build === "task") allFields = (taskSchema(entry.task_type) || {}).fields || [];
    const onChange = () => config.patch({niuza: {options: {[entry.value]: clone(this.optionsOf(entry))}}});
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
