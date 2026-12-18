// 一键长草: task list (left), settings of the selected task (middle). The log and screenshot panels on the
// right are shared and owned by main.js.

import {errorText, post} from "../api.js";
import {append, clear, h, icon, iconButton, nextId} from "../dom.js";
import {postActions} from "../device.js";
import {makeSortable, moveItem} from "../drag.js";
import {Form, fieldsOfTab} from "../form.js";
import {L, bindText, onLangChange, t, weekdayName} from "../i18n.js";
import {clone, isObject} from "../paths.js";
import {readOnlyRows} from "../readonly.js";
import {entrySharing, newTaskParams} from "../shared.js";
import {catalog, config, queue, runState, taskSchema} from "../store.js";
import {confirmDialog, openDialog, promptDialog, toast} from "../ui.js";
import {WEEKDAYS, settingsTabs, setWeekday, taskWeekdays} from "../weekdays.js";

const TABS = ["general", "advanced", "weekdays"];

export function taskLabel(task) {
  if (task.name) return task.name;
  const schema = taskSchema(task.type);
  return schema ? L(schema.label, task.type) : task.type;
}

function newTaskId() {
  const alphabet = "abcdefghijklmnopqrstuvwxyz0123456789";
  const taken = new Set(queue.tasks.map((task) => task.id));
  for (;;) {
    const bytes = crypto.getRandomValues(new Uint8Array(6));
    const id = [...bytes].map((byte) => alphabet[byte % alphabet.length]).join("");
    if (!taken.has(id)) return id;
  }
}

export class FarmView {
  constructor() {
    this.selectedId = null;
    this.tab = "general";
    this.form = null; // the selected task's form, while one is shown
    this.visibleTabs = settingsTabs(null);

    this.list = h("ul", {class: "task-list", i18nLabel: "farm.task_list"});
    makeSortable(this.list, {item: ".task-row", handle: ".grip", onMove: (from, to, how) => this.moveTask(from, to, how.keyboard ? ".grip" : null)});

    const tools = h(
      "div",
      {class: "task-tools"},
      iconButton("plus", "btn.add_task", () => this.addTask(), {class: "tool-add"}),
      (this.upButton = iconButton("up", "btn.move_up", () => this.moveSelected(-1))),
      (this.downButton = iconButton("down", "btn.move_down", () => this.moveSelected(1))),
      (this.renameButton = iconButton("pencil", "btn.rename", () => this.renameSelected())),
      (this.duplicateButton = iconButton("copy", "btn.duplicate", () => this.duplicateSelected())),
      (this.deleteButton = iconButton("trash", "btn.delete", () => this.deleteSelected())),
      h("span", {class: "spacer"}),
      iconButton("import", "btn.import", () => this.importTasks()),
    );
    const selectors = h(
      "div",
      {class: "segmented segmented-buttons"},
      h("button", {type: "button", class: "seg", i18n: "btn.select_all", on: {click: () => this.setAll(() => true)}}),
      h("button", {type: "button", class: "seg", i18n: "btn.clear", on: {click: () => this.setAll(() => false)}}),
      h("button", {type: "button", class: "seg", i18n: "btn.invert", on: {click: () => this.setAll((task) => !task.enabled)}}),
    );

    this.postAction = h("select", {class: "input", id: nextId("post")});
    this.postAction.addEventListener("change", () => config.patch({post_action: this.postAction.value}));
    const postRow = h("div", {class: "post-action"}, h("label", {htmlFor: this.postAction.id, i18n: "post_action.label"}), this.postAction);

    this.startButton = h("button", {type: "button", class: "btn btn-start", on: {click: () => this.startOrStop()}});

    const left = h("section", {class: "col col-tasks"}, h("div", {class: "panel task-panel"}, h("div", {class: "task-scroll"}, this.list), tools, selectors), postRow, this.startButton);

    // Middle: settings of the selected task.
    this.headTitle = h("h2", {class: "panel-title"});
    this.headType = h("span", {class: "muted type-tag"});
    this.tabButtons = {};
    const tabs = h("div", {class: "segmented", attrs: {role: "tablist"}});
    for (const tab of TABS) {
      const button = h("button", {type: "button", class: "seg", id: `farm-tab-${tab}`, attrs: {role: "tab", "aria-controls": "farm-settings-body"}, i18n: `tab.${tab}`, on: {click: () => this.setTab(tab)}});
      this.tabButtons[tab] = button;
      tabs.append(button);
    }
    tabs.addEventListener("keydown", (event) => {
      const order = this.visibleTabs;
      const index = order.indexOf(this.tab);
      if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
        event.preventDefault();
        const next = order[(index + (event.key === "ArrowRight" ? 1 : order.length - 1)) % order.length];
        this.setTab(next);
        this.tabButtons[next].focus();
      }
    });
    this.body = h("div", {class: "settings-body", id: "farm-settings-body", attrs: {role: "tabpanel"}});

    this.runOnceButton = h("button", {type: "button", class: "btn", on: {click: () => this.runOnce()}}, icon("play", 14), h("span", {i18n: "btn.run_once"}));
    const runOnce = h("div", {class: "run-once"}, h("span", {class: "spacer"}), this.runOnceButton);

    this.middle = h("section", {class: "col col-settings"}, h("div", {class: "panel settings-panel"}, h("div", {class: "panel-head"}, this.headTitle, this.headType), tabs, this.body, runOnce));

    // First visit (DESIGN 11): while no device has ever answered, a hint that leads to 设置 → 连接设置.
    this.onOpenSettings = null;
    this.hint = h(
      "div",
      {class: "setup-hint", attrs: {role: "note"}, hidden: true},
      icon("info", 18),
      h("p", {class: "setup-hint-text", i18n: "farm.hint.text"}),
      h("div", {class: "setup-hint-actions"}, h("button", {type: "button", class: "btn btn-primary", i18n: "farm.hint.open", on: {click: () => this.onOpenSettings && this.onOpenSettings()}}), iconButton("x", "farm.hint.dismiss", () => runState.dismissSetupHint(), {class: "setup-hint-close"})),
    );
    this.el = h("section", {class: "view view-farm", dataset: {view: "farm"}}, this.hint, left, this.middle);

    queue.on("reload", () => this.renderAll());
    // 自动战斗 edits the params of the task it shares (DESIGN 7.4) while this page is hidden: the form is built again
    // when it is shown. A change here (an order that makes another task the shared one) updates the line at once.
    this.stale = false;
    queue.on("change", () => {
      if (!this.el.classList.contains("active")) this.stale = true;
      else this.renderSharedNote();
    });
    // The server moved a base plan on (DESIGN 9.6): only that number of the open form changes.
    queue.on("plan_index", (ids) => {
      if (this.form && ids.includes(this.selectedId)) this.form.refreshField("plan_index");
    });
    runState.on("state", () => this.renderHint());
    config.on("reload", () => this.renderPostAction());
    // 退出容器 is offered with a container or the preset Waydroid: follow a changed preset and the server's state.
    config.on("change", (partial) => {
      if (partial && partial.connection) this.renderPostAction();
    });
    runState.on("state", () => this.renderPostAction());
    runState.on("run", () => this.renderRun());
    onLangChange(() => this.renderAll());
    this.renderAll();
  }

  onShow() {
    if (this.stale) this.renderSettings();
    this.stale = false;
  }

  // The quiet line on the task whose settings 自动战斗 shares (DESIGN 7.4); not on 周计划, which belongs to the list.
  renderSharedNote() {
    if (!this.sharedNote) return;
    const task = this.selectedTask();
    const entry = this.tab === "weekdays" ? null : entrySharing(task, queue.tasks, catalog.minigames.entries);
    this.sharedNote.hidden = !entry;
    this.sharedNote.textContent = entry ? t("farm.shared", {entry: L(entry.label, entry.value)}) : "";
  }

  renderHint() {
    this.hint.hidden = !runState.setupHint;
    this.el.classList.toggle("with-hint", runState.setupHint);
  }

  renderAll() {
    this.renderHint();
    if (!queue.find(this.selectedId)) this.selectedId = queue.tasks.length ? queue.tasks[0].id : null;
    this.renderList();
    this.renderSettings();
    this.renderPostAction();
    this.renderRun();
  }

  // Left column -----------------------------------------------------------------------------------------------------

  renderList(focus) {
    clear(this.list);
    queue.tasks.forEach((task, index) => this.list.append(this.taskRow(task, index)));
    if (!queue.tasks.length) this.list.append(h("li", {class: "empty", i18n: "farm.no_tasks"}));
    const index = queue.tasks.findIndex((task) => task.id === this.selectedId);
    this.upButton.disabled = index <= 0;
    this.downButton.disabled = index < 0 || index >= queue.tasks.length - 1;
    for (const button of [this.renameButton, this.duplicateButton, this.deleteButton]) button.disabled = index < 0;
    if (focus) this.list.querySelector(`.task-row[data-id="${CSS.escape(focus.id)}"] ${focus.selector}`)?.focus();
  }

  taskRow(task, index) {
    const selected = task.id === this.selectedId;
    const label = taskLabel(task);
    const box = h("input", {type: "checkbox", checked: task.enabled, attrs: {"aria-label": label}});
    box.addEventListener("change", () => {
      task.enabled = box.checked;
      box.closest(".task-row")?.classList.toggle("off", !box.checked);
      queue.changed();
    });
    const name = h("button", {type: "button", class: "task-name", text: label, title: task.name ? `${label} (${task.type})` : label, attrs: {"aria-pressed": String(selected)}});
    name.addEventListener("click", () => this.select(task.id));
    name.addEventListener("keydown", (event) => {
      if (event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
        event.preventDefault();
        this.select(task.id, false);
        this.moveSelected(event.key === "ArrowUp" ? -1 : 1, ".task-name");
      }
    });
    // Same action as the name button, so keyboard users get one stop per row for it.
    const gear = h("button", {type: "button", class: ["icon-btn", "gear", selected && "active"], tabIndex: -1, i18nLabel: "farm.task_settings", i18nTitle: "farm.task_settings", attrs: {"aria-pressed": String(selected)}, on: {click: () => this.select(task.id)}}, icon("gear", 16));
    const grip = h("button", {type: "button", class: "grip", i18nLabel: "btn.drag", i18nTitle: "btn.drag"}, icon("grip", 14));
    const unknown = catalog.cli_types.length && !catalog.cli_types.includes(task.type);
    const warn = unknown ? h("span", {class: "warn-mark", title: t("msg.needs_newer_cli")}, icon("warn", 14)) : null;
    return h("li", {class: ["task-row", selected && "selected", !task.enabled && "off"], dataset: {id: task.id, index: String(index)}}, grip, box, name, warn, gear);
  }

  select(id, render = true) {
    if (this.selectedId === id) return;
    this.selectedId = id;
    if (render) {
      this.renderList({id, selector: ".task-name"});
      this.renderSettings();
    }
  }

  moveTask(from, to, focusSelector) {
    moveItem(queue.tasks, from, to);
    queue.changed();
    const task = queue.tasks[to];
    this.renderList(focusSelector ? {id: task.id, selector: focusSelector} : null);
  }

  moveSelected(delta, focusSelector) {
    const index = queue.tasks.findIndex((task) => task.id === this.selectedId);
    const to = index + delta;
    if (index < 0 || to < 0 || to >= queue.tasks.length) return;
    this.moveTask(index, to, focusSelector || null);
    if (!focusSelector) (delta < 0 ? this.upButton : this.downButton).focus();
  }

  setAll(rule) {
    for (const task of queue.tasks) task.enabled = rule(task);
    queue.changed();
    this.renderList();
  }

  async addTask() {
    const types = catalog.order.filter((type) => catalog.tasks[type] && catalog.tasks[type].addable);
    const list = h("div", {class: "picker"});
    let chosen = null;
    const dialogDone = () => list.closest("dialog")?.close();
    for (const type of types) {
      const schema = catalog.tasks[type];
      const known = !catalog.cli_types.length || catalog.cli_types.includes(type);
      const button = h("button", {type: "button", class: "picker-item", disabled: !known}, h("span", {class: "picker-label", text: L(schema.label, type)}), h("span", {class: "muted", text: type}));
      if (!known) button.append(h("span", {class: "picker-note", i18n: "msg.needs_newer_cli"}));
      button.addEventListener("click", () => {
        chosen = type;
        dialogDone();
      });
      list.append(button);
    }
    await openDialog({titleKey: "farm.add_task_title", body: list, buttons: [{key: "btn.cancel", value: null}]});
    if (!chosen) return;
    // A first 自动肉鸽 task starts with the settings 自动战斗 has kept for it (DESIGN 7.4).
    const params = newTaskParams(chosen, queue.tasks, catalog.minigames.entries, config.doc.niuza && config.doc.niuza.options, catalog.tasks[chosen].defaults);
    const task = {id: newTaskId(), type: chosen, name: "", enabled: true, weekdays: WEEKDAYS.slice(), params};
    queue.tasks.push(task);
    queue.changed();
    this.selectedId = task.id;
    this.renderList({id: task.id, selector: ".task-name"});
    this.renderSettings();
  }

  selectedTask() {
    return queue.find(this.selectedId);
  }

  async renameSelected() {
    const task = this.selectedTask();
    if (!task) return;
    const schema = taskSchema(task.type);
    const value = await promptDialog({titleKey: "farm.rename_title", labelKey: "farm.rename_prompt", value: task.name, placeholder: schema ? L(schema.label, task.type) : task.type});
    if (value === null) return;
    const live = queue.find(task.id);
    if (!live) return;
    live.name = value.trim();
    queue.changed();
    this.renderList({id: live.id, selector: ".task-name"});
    this.renderHead();
  }

  duplicateSelected() {
    const index = queue.tasks.findIndex((task) => task.id === this.selectedId);
    if (index < 0) return;
    const copy = {...clone(queue.tasks[index]), id: newTaskId()};
    queue.tasks.splice(index + 1, 0, copy);
    queue.changed();
    this.selectedId = copy.id;
    this.renderList({id: copy.id, selector: ".task-name"});
    this.renderSettings();
  }

  async deleteSelected() {
    const task = this.selectedTask();
    if (!task) return;
    const ok = await confirmDialog({titleKey: "farm.delete_title", message: t("farm.delete_confirm", {name: taskLabel(task)}), okKey: "btn.delete", danger: true});
    if (!ok) return;
    const index = queue.tasks.findIndex((item) => item.id === task.id);
    if (index < 0) return;
    queue.tasks.splice(index, 1);
    queue.changed();
    const next = queue.tasks[Math.min(index, queue.tasks.length - 1)];
    this.selectedId = next ? next.id : null;
    this.renderList(next ? {id: next.id, selector: ".task-name"} : null);
    this.renderSettings();
  }

  async importTasks() {
    const area = h("textarea", {class: "input mono", rows: 12, spellcheck: false, i18nPlaceholder: "import.placeholder"});
    const name = nextId("mode");
    const append = h("input", {type: "radio", name, value: "append", checked: true});
    const replace = h("input", {type: "radio", name, value: "replace"});
    const error = h("p", {class: "field-error", hidden: true, attrs: {role: "alert"}});
    const body = h(
      "div",
      {class: "import-form"},
      h("p", {class: "help", i18n: "import.help"}),
      area,
      h("div", {class: "radio-row"}, h("label", {class: "check"}, append, h("span", {i18n: "import.append"})), h("label", {class: "check"}, replace, h("span", {i18n: "import.replace"}))),
      error,
    );
    const result = await openDialog({
      titleKey: "import.title",
      body,
      wide: true,
      initialFocus: area,
      buttons: [
        {key: "btn.cancel", value: null},
        {
          key: "btn.import",
          primary: true,
          action: async () => {
            error.hidden = true;
            if (!(await queue.flush())) return false;
            try {
              return await post("/api/queue/import", {text: area.value, mode: replace.checked ? "replace" : "append"});
            } catch (failure) {
              error.textContent = errorText(failure);
              error.hidden = false;
              return false;
            }
          },
        },
      ],
    });
    if (!result) return;
    const before = new Set(queue.tasks.map((task) => task.id));
    queue.replace(result);
    const added = queue.tasks.filter((task) => !before.has(task.id));
    if (added.length) {
      this.selectedId = added[0].id;
      this.renderAll();
    }
    const warnings = Array.isArray(result.warnings) ? result.warnings : [];
    if (warnings.length) toast([t("import.done_warnings", {count: added.length}), ...warnings], "warn", 0);
    else toast(t("import.done", {count: added.length}), "info");
  }

  // Middle column ---------------------------------------------------------------------------------------------------

  setTab(tab) {
    if (this.tab === tab) return;
    this.tab = tab;
    this.renderSettings();
  }

  renderHead() {
    const task = this.selectedTask();
    this.headType.textContent = task ? task.type : "";
    if (!task) {
      bindText(this.headTitle, "farm.no_selection");
      return;
    }
    delete this.headTitle.dataset.i18n;
    this.headTitle.textContent = taskLabel(task);
  }

  renderSettings() {
    this.renderHead();
    const task = this.selectedTask();
    // 周计划 only for task types with a weekly schedule; a task without it shows 常规设置 instead.
    this.visibleTabs = settingsTabs(task ? taskSchema(task.type) : null);
    if (!this.visibleTabs.includes(this.tab)) this.tab = "general";
    for (const [tab, button] of Object.entries(this.tabButtons)) {
      const active = tab === this.tab;
      const hide = !this.visibleTabs.includes(tab);
      // A focused tab that disappears hands the focus to the active one instead of dropping it on the page.
      if (hide && document.activeElement === button) this.tabButtons[this.tab].focus();
      button.hidden = hide;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
    }
    this.body.setAttribute("aria-labelledby", `farm-tab-${this.tab}`);
    clear(this.body);
    this.form = null;
    if (!task) {
      this.body.append(h("p", {class: "empty", i18n: "farm.no_selection_help"}));
      this.renderRun();
      return;
    }
    if (!isObject(task.params)) task.params = {};
    this.sharedNote = h("p", {class: "help form-help farm-shared", hidden: true});
    this.body.append(this.sharedNote);
    this.renderSharedNote();
    if (this.tab === "weekdays") {
      this.body.append(this.weekdayEditor(task));
    } else {
      const schema = taskSchema(task.type);
      const allFields = schema ? schema.fields : [];
      const fields = fieldsOfTab(allFields, this.tab);
      if (!schema) this.body.append(h("p", {class: "empty", text: t("farm.no_schema", {type: task.type})}));
      else if (schema.addable === false) this.body.append(this.readOnly(schema, task));
      else if (!fields.length) this.body.append(h("p", {class: "empty", i18n: allFields.length ? "farm.no_fields_tab" : "farm.no_fields"}));
      else {
        const general = this.tab === "general";
        this.form = new Form({fields, allFields, getParams: () => queue.find(task.id)?.params || {}, onChange: () => queue.changed(), idPrefix: `task-${task.id}`, help: general ? schema.help : null, info: general ? schema.info : null});
        this.body.append(this.form.el);
      }
    }
    this.renderRun();
  }

  // A task of a type that cannot be added any more (DESIGN 6.1): what it sends, as plain text, under one quiet line
  // that says where the feature lives now (the schema's `help`) or that it can only be removed. Nothing is editable;
  // the list's rename, tick, order, duplicate and delete work as for any task.
  readOnly(schema, task) {
    const rows = readOnlyRows(schema, task.params);
    const list = h("dl", {class: "readonly-list"});
    for (const row of rows) list.append(h("dt", {text: row.label, title: row.key}), h("dd", {}, row.lines.length ? row.lines.map((line) => h("div", {text: line})) : h("span", {class: "muted", text: "—"})));
    const help = L(schema.help);
    return h("div", {class: "form readonly-form"}, h("p", {class: "help form-help", text: help || t("farm.readonly")}), rows.length ? list : h("p", {class: "empty", i18n: "farm.readonly_empty"}));
  }

  // 周计划 (the GUI's 启用周计划; task types with `weekly_schedule`): the game days on which Link Start! and timers run
  // this task. All seven ticked is the default; Run Once ignores the days.
  weekdayEditor(task) {
    const days = taskWeekdays(task);
    const note = h("p", {class: "field-note", i18n: "weekdays.none", hidden: days.length > 0, attrs: {"aria-live": "polite"}});
    const boxes = h("div", {class: "checks", i18nLabel: "tab.weekdays", attrs: {role: "group"}});
    for (const day of WEEKDAYS) {
      const box = h("input", {type: "checkbox", id: nextId(`task-${task.id}-day${day}`), checked: days.includes(day)});
      box.addEventListener("change", () => {
        const live = queue.find(task.id);
        if (!live) return;
        live.weekdays = setWeekday(taskWeekdays(live), day, box.checked);
        note.hidden = live.weekdays.length > 0;
        queue.changed();
      });
      boxes.append(h("label", {class: "check", htmlFor: box.id}, box, h("span", {text: weekdayName(day)})));
    }
    return h("div", {class: "form"}, boxes, h("p", {class: "help", i18n: "weekdays.help"}), note);
  }

  renderPostAction() {
    if (!config.doc) return;
    const current = config.doc.post_action || "none";
    const values = postActions(current, config.doc.connection && config.doc.connection.preset, runState.container);
    // Rebuilt only when the choices change, so an open list is not closed by every state update.
    if (values.join() !== [...this.postAction.options].map((option) => option.value).join()) {
      clear(this.postAction);
      for (const value of values) this.postAction.append(h("option", {value, i18n: `post_action.${value}`}));
    }
    this.postAction.value = current;
  }

  // Runs --------------------------------------------------------------------------------------------------------------

  renderRun() {
    const run = runState.run;
    const idle = run.state === "idle";
    clear(this.startButton);
    if (idle) {
      append(this.startButton, [h("span", {i18n: "btn.link_start"})]);
    } else {
      append(this.startButton, [h("span", {i18n: run.state === "stopping" ? "state.stopping" : "btn.stop"})]);
    }
    this.startButton.classList.toggle("is-stop", !idle);
    this.startButton.disabled = run.state === "stopping";
    this.runOnceButton.disabled = !idle || !this.selectedTask();
  }

  async startOrStop() {
    if (!runState.idle) {
      await runState.stop();
      return;
    }
    this.startButton.disabled = true;
    try {
      const saved = await Promise.all([queue.flush(), config.flush()]);
      if (!saved.every(Boolean)) return;
      runState.fromResponse(await post("/api/run", {kind: "queue"}));
    } catch (error) {
      // Enabled tasks, but none on today's game day (DESIGN section 8): say so in the page's language.
      const weekday = error.field === "weekdays" && error.body ? error.body.weekday : null;
      if (WEEKDAYS.includes(weekday)) toast(t("farm.nothing_today", {day: weekdayName(weekday)}), "warn");
      else toast(errorText(error), "error");
    } finally {
      this.renderRun();
    }
  }

  async runOnce() {
    const task = this.selectedTask();
    if (!task || !runState.idle) return;
    this.runOnceButton.disabled = true;
    try {
      const saved = await Promise.all([queue.flush(), config.flush()]);
      if (!saved.every(Boolean)) return;
      runState.fromResponse(await post("/api/run", {kind: "task", id: task.id}));
    } catch (error) {
      toast(errorText(error), "error");
    } finally {
      this.renderRun();
    }
  }
}
