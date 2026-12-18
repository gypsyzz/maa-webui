// The control of `oper_skills` and `oper_support` fields (DESIGN 6.6): the operator search of 干员培养 with 添加, then one
// row per stored operator (number, name, its skill or 助战, remove), reordered by dragging the grip or with ↑ / ↓ on it,
// and 清空 with a confirmation. Rows the form cannot show are kept as they are, with a note, and can only be moved or
// removed. Nothing is written unless the user changes something. The rules are in operlist.js.

import {h, icon, iconButton} from "./dom.js";
import {makeSortable, moveItem} from "./drag.js";
import {t} from "./i18n.js";
import {EXTRA, MAX_ROWS, canAdd, hasName, newItem, readItems, sameClass, setExtra, skillChoices} from "./operlist.js";
import {findOperator, operatorName, operatorRows} from "./operplans.js";
import {plainInline} from "./readonly.js";
import {optionEvents, optionsDoc} from "./store.js";
import {suggestList} from "./suggest.js";
import {confirmDialog} from "./ui.js";

// `value()` is the stored value now, `write(next)` stores a new one (the form's write: saves and re-checks show_if).
export function operListControl(field, {id, labelId, value, write}) {
  const kind = field.kind;
  let operators = null;
  let loaded = false;
  let doc = null;
  let rows = [];
  let chosen = null;
  let pickNote = null; // why 添加 did nothing: "oper.pick_first" or "oper.already_listed"

  const input = h("input", {type: "text", id, class: "input", autocomplete: "off", spellcheck: false, i18nPlaceholder: "oper.search", i18nLabel: "oper.search"});
  const suggest = suggestList(input, () => rows, {labelKey: "oper.show_list", onPick: (row) => (chosen = row.op)});
  const addButton = h("button", {type: "button", class: "btn", i18n: "btn.add"});
  const clearButton = h("button", {type: "button", class: "btn btn-small btn-quiet plan-clear", i18n: "btn.clear"});
  const note = h("p", {class: "field-note", hidden: true, attrs: {"aria-live": "polite"}});
  const classNote = h("p", {class: "field-note", hidden: true, i18n: "oper.same_class"});
  const list = h("ol", {class: "plan-list oper-list", attrs: {"aria-labelledby": labelId}});
  const empty = h("p", {class: "help plan-empty", i18n: kind === "oper_support" ? "oper.empty_start" : "oper.empty_extra"});

  const stored = () => value();
  const entries = () => readItems(stored(), kind, operators).rows;

  const renderBar = () => {
    const current = stored();
    const isList = Array.isArray(current);
    const full = isList && !canAdd(kind, current);
    const blocked = !isList || (loaded && !operators) || full;
    input.disabled = blocked;
    addButton.disabled = blocked;
    clearButton.disabled = isList && !current.length;
    const key = !isList ? "oper.not_list" : loaded && !operators ? "oper.unavailable_list" : full ? "oper.full" : pickNote;
    note.hidden = !key;
    note.textContent = key ? t(key, {max: MAX_ROWS[kind]}) : "";
    classNote.hidden = !(kind === "oper_support" && sameClass(entries()));
  };

  const extraControl = (row, index) => {
    if (kind === "oper_support") {
      const box = h("input", {type: "checkbox", checked: row.item.use_support === true});
      box.addEventListener("change", () => {
        const next = stored().slice();
        next[index] = setExtra(row, kind, box.checked);
        write(next);
      });
      return h("label", {class: "check oper-extra"}, box, h("span", {i18n: "oper.support"}));
    }
    const {values, extra} = skillChoices(row);
    const select = h("select", {class: "input", i18nLabel: "oper.skill_of", disabled: values.length === 1 && extra === null});
    for (const option of values) select.append(h("option", {value: String(option), text: option ? t("copilot.skill_n", {n: option}) : t("copilot.skill_default")}));
    if (extra !== null) select.append(h("option", {value: String(extra), text: t("form.current_value", {value: String(extra)})}));
    select.value = String(Number.isInteger(row.item.skill) ? row.item.skill : 0);
    select.addEventListener("change", () => {
      const next = stored().slice();
      next[index] = setExtra(row, kind, Number(select.value));
      write(next);
    });
    return h("label", {class: "oper-extra"}, select);
  };

  const itemRow = (row, index) => {
    const grip = h("button", {type: "button", class: "grip", i18nLabel: "btn.drag", i18nTitle: "btn.drag"}, icon("grip", 14));
    const remove = iconButton("x", "btn.delete", () => {
      const next = stored().slice();
      next.splice(index, 1);
      write(next);
      renderList(Math.min(index, next.length - 1));
      if (!next.length) input.focus();
    });
    const name = row.op ? operatorName(row.op, true) : row.note ? "?" : row.item.name;
    const head = h("div", {class: "plan-head"}, grip, h("span", {class: "plan-num", text: `${index + 1}.`}), h("span", {class: "plan-name", text: name, title: name}));
    const item = h("li", {class: ["plan-row", "oper-row", row.note && "plan-kept"], dataset: {index: String(index)}}, head);
    if (row.note) {
      head.append(remove);
      item.append(h("p", {class: "field-note", text: t(`oper.kept.${row.note}`, row.vars)}), h("code", {class: "plan-raw", text: plainInline(row.item, true)}));
    } else {
      head.append(extraControl(row, index), remove);
      if (row.unlisted) item.append(h("p", {class: "field-note", i18n: "oper.unlisted"}));
    }
    return item;
  };

  const renderList = (focusIndex = -1, focusSelector = ".grip") => {
    const all = entries();
    list.replaceChildren(...all.map((row, index) => itemRow(row, index)));
    empty.hidden = all.length > 0 || !Array.isArray(stored());
    renderBar();
    if (focusIndex >= 0) list.children[focusIndex]?.querySelector(focusSelector)?.focus();
  };

  makeSortable(list, {
    item: ".plan-row",
    handle: ".grip",
    onMove: (from, to, how) => {
      const next = stored().slice();
      moveItem(next, from, to);
      write(next);
      renderList(how.keyboard ? to : -1);
    },
  });

  const add = () => {
    if (!canAdd(kind, stored()) || !operators) return;
    const op = chosen || findOperator(rows, input.value);
    pickNote = !op ? "oper.pick_first" : hasName(entries(), op.name) ? "oper.already_listed" : null;
    if (pickNote) return renderBar();
    write([...stored(), newItem(kind, op)]);
    input.value = "";
    chosen = null;
    renderList();
    list.lastElementChild?.scrollIntoView({block: "nearest"});
  };

  const clearAll = async () => {
    const current = stored();
    if (Array.isArray(current) && !current.length) return;
    const ok = await confirmDialog({titleKey: "oper.clear_title", message: t("oper.clear_list_confirm"), okKey: "btn.clear", danger: true});
    if (!ok) return;
    write([]);
    renderList();
  };

  input.addEventListener("input", () => {
    chosen = findOperator(rows, input.value);
    if (pickNote) {
      pickNote = null;
      renderBar();
    }
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.defaultPrevented) {
      event.preventDefault();
      add();
    }
  });
  addButton.addEventListener("click", add);
  clearButton.addEventListener("click", clearAll);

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
    if (!list.isConnected) off();
    else if (source === field.options_from) load();
  });
  renderList();
  load();

  return h(
    "div",
    {class: ["field-control", "oper-plans", `oper-list-${EXTRA[kind]}`]},
    h("div", {class: "plan-add"}, h("div", {class: "suggest-wrap"}, input, suggest.button, suggest.list), addButton),
    note,
    empty,
    list,
    classNote,
    h("div", {class: "plan-tools"}, clearButton),
  );
}

// A string field with `options_from: operators` (指定助战干员): suggestions from the operator list; picking one puts
// in the Chinese name, which is what MaaCore matches. Typing finds the English name too.
export function operatorSuggest(input) {
  let rows = [];
  const suggest = suggestList(input, () => rows, {labelKey: "oper.show_list"});
  optionsDoc("operators").then((doc) => {
    const operators = doc.available === true && Array.isArray(doc.options) ? doc.options : [];
    rows = operatorRows(operators).map((row) => ({...row, value: row.op.name, text: operatorName(row.op) !== row.op.name ? operatorName(row.op) : ""}));
    suggest.refresh();
  });
  return suggest;
}
