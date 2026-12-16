// The control of an `oper_plans` field (DESIGN 6.5), the GUI's 干员培养 settings: an operator search with 添加, then
// one compact entry per stored plan (number, name, a select per goal, remove), reordered by dragging the grip or with
// ↑ / ↓ on it, and 清空 with a confirmation. Entries the form cannot show are kept as they are, with a note; they can
// only be moved or removed. Nothing is written unless the user changes something. The rules are in operplans.js.

import {h, icon, iconButton} from "./dom.js";
import {makeSortable, moveItem} from "./drag.js";
import {t} from "./i18n.js";
import {GOALS, entryName, findOperator, goalChoices, goalText, goalValue, newPlan, operatorRows, planEntries, setGoal} from "./operplans.js";
import {optionEvents, optionsDoc} from "./store.js";
import {suggestList} from "./suggest.js";
import {confirmDialog} from "./ui.js";

const GOAL_LABEL = {elite: ["oper.elite"], skill_level: ["oper.skill_level"], m1: ["oper.skill", {n: 1}], m2: ["oper.skill", {n: 2}], m3: ["oper.skill", {n: 3}]};

// `value()` is the stored value now, `write(next)` stores a new one (the form's write: saves and re-checks show_if).
export function operPlansControl(field, {id, labelId, value, write}) {
  let operators = null; // the operator list; null while loading or when there is none
  let loaded = false;
  let doc = null;
  let rows = [];
  let chosen = null;
  let pickNote = false; // 添加 was pressed without an operator of the list

  const input = h("input", {type: "text", id, class: "input", autocomplete: "off", spellcheck: false, i18nPlaceholder: "oper.search", i18nLabel: "oper.search"});
  const suggest = suggestList(input, () => rows, {labelKey: "oper.show_list", onPick: (row) => (chosen = row.op)});
  const addButton = h("button", {type: "button", class: "btn", i18n: "btn.add"});
  const clearButton = h("button", {type: "button", class: "btn btn-small btn-quiet plan-clear", i18n: "btn.clear"});
  const note = h("p", {class: "field-note", hidden: true, attrs: {"aria-live": "polite"}});
  const list = h("ol", {class: "plan-list", attrs: {"aria-labelledby": labelId}});
  const empty = h("p", {class: "help plan-empty", i18n: "oper.empty"});

  const plans = () => value();

  // Add bar and note: nothing can be added without operator data or to a stored value that is not a list.
  const renderBar = () => {
    const isList = Array.isArray(plans());
    const blocked = !isList || (loaded && !operators);
    input.disabled = blocked;
    addButton.disabled = blocked;
    clearButton.disabled = isList && !plans().length;
    const key = !isList ? "oper.not_list" : loaded && !operators ? "oper.unavailable" : pickNote ? "oper.pick_first" : null;
    note.hidden = !key;
    note.textContent = key ? t(key) : "";
  };

  const goalSelect = (entry, index, goal) => {
    const {values, extra} = goalChoices(entry, goal);
    const select = h("select", {class: "input", dataset: {goal}, disabled: values.length === 1 && extra === null});
    for (const option of values) select.append(h("option", {value: String(option), text: goalText(goal, option)}));
    if (extra !== null) select.append(h("option", {value: String(extra), text: t("form.current_value", {value: goalText(goal, extra)})}));
    select.value = String(goalValue(entry, goal));
    select.addEventListener("change", () => {
      const next = plans().slice();
      next[index] = setGoal(entry, goal, Number(select.value));
      write(next);
      replaceRow(index, goal);
    });
    const [key, vars] = GOAL_LABEL[goal];
    return h("label", {class: ["plan-goal", `plan-goal-${goal}`]}, h("span", {class: "plan-goal-label", text: t(key, vars)}), select);
  };

  const planRow = (entry, index) => {
    const grip = h("button", {type: "button", class: "grip", i18nLabel: "btn.drag", i18nTitle: "btn.drag"}, icon("grip", 14));
    const remove = iconButton("x", "btn.delete", () => {
      const next = plans().slice();
      next.splice(index, 1);
      write(next);
      renderList(Math.min(index, next.length - 1));
      if (!next.length) input.focus();
    });
    const name = entryName(entry);
    const head = h("div", {class: "plan-head"}, grip, h("span", {class: "plan-num", text: `${index + 1}.`}), h("span", {class: "plan-name", text: name, title: name}), remove);
    const row = h("li", {class: ["plan-row", entry.note && "plan-kept"], dataset: {index: String(index)}}, head);
    if (entry.note) {
      const raw = JSON.stringify(entry.plan);
      row.append(h("p", {class: "field-note", text: t(`oper.kept.${entry.note}`, entry.vars)}), h("code", {class: "plan-raw mono", text: raw === undefined ? String(entry.plan) : raw, title: JSON.stringify(entry.plan, null, 2) || ""}));
    } else {
      row.append(h("div", {class: "plan-goals"}, GOALS.map((goal) => goalSelect(entry, index, goal))));
    }
    return row;
  };

  const entries = () => planEntries(plans(), operators).entries;

  // After a goal changed: that entry alone, since the GUI's rules may have changed its other goals; the select keeps the focus.
  const replaceRow = (index, goal) => {
    const old = list.children[index];
    const entry = entries()[index];
    if (!old || !entry) return renderList();
    const row = planRow(entry, index);
    old.replaceWith(row);
    row.querySelector(`select[data-goal="${goal}"]`)?.focus();
    renderBar();
  };

  const renderList = (focusIndex = -1, focusSelector = ".grip") => {
    const all = entries();
    list.replaceChildren(...all.map((entry, index) => planRow(entry, index)));
    empty.hidden = all.length > 0 || !Array.isArray(plans());
    renderBar();
    if (focusIndex >= 0) list.children[focusIndex]?.querySelector(focusSelector)?.focus();
  };

  makeSortable(list, {
    item: ".plan-row",
    handle: ".grip",
    onMove: (from, to, how) => {
      const next = plans().slice();
      moveItem(next, from, to);
      write(next);
      renderList(how.keyboard ? to : -1);
    },
  });

  const add = () => {
    if (!Array.isArray(plans()) || !operators) return;
    const op = chosen || findOperator(rows, input.value);
    pickNote = !op;
    if (!op) return renderBar();
    write([...plans(), newPlan(op)]);
    input.value = "";
    chosen = null;
    renderList();
    list.lastElementChild?.scrollIntoView({block: "nearest"});
  };

  const clearAll = async () => {
    const isList = Array.isArray(plans());
    if (isList && !plans().length) return;
    const ok = await confirmDialog({titleKey: "oper.clear_title", message: t("oper.clear_confirm"), okKey: "btn.clear", danger: true});
    if (!ok) return;
    write([]);
    renderList();
  };

  input.addEventListener("input", () => {
    chosen = findOperator(rows, input.value);
    if (pickNote) {
      pickNote = false;
      renderBar();
    }
  });
  // Enter adds, unless it picked a row of the open list (the list handles that first).
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.defaultPrevented) {
      event.preventDefault();
      add();
    }
  });
  addButton.addEventListener("click", add);
  clearButton.addEventListener("click", clearAll);

  // The operator data: fetched once per page (store.js) and again when it is marked stale (after an update).
  const load = () =>
    optionsDoc(field.options_from).then((loadedDoc) => {
      if (loadedDoc === doc && loaded) return;
      doc = loadedDoc;
      loaded = true;
      operators = doc.available === true && Array.isArray(doc.options) ? doc.options : null;
      rows = operatorRows(operators);
      chosen = findOperator(rows, input.value);
      suggest.refresh();
      renderList();
    });
  const off = optionEvents.on("stale", (source) => {
    if (!list.isConnected) off(); // this form is gone
    else if (source === field.options_from) load();
  });
  renderList();
  load();

  return h(
    "div",
    {class: "field-control oper-plans"},
    h("div", {class: "plan-add"}, h("div", {class: "suggest-wrap"}, input, suggest.button, suggest.list), addButton),
    note,
    empty,
    list,
    h("div", {class: "plan-tools"}, clearButton),
  );
}
