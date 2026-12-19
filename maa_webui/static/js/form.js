// Generic form renderer over the field format of DESIGN 6.1. It writes only the keys its fields name (through
// schema.writeField, which applies `omit`) and never touches other keys of the params object. `show_if` is
// re-evaluated after every change. Labels follow the current language (L falls back to the other one, then the key).

import {append, h, icon, iconButton, nextId} from "./dom.js";
import {makeSortable, moveItem} from "./drag.js";
import {dropsControl} from "./dropsfield.js";
import {L, formatTime, lang, t, weekdayName} from "./i18n.js";
import {infoText, knownInfo} from "./info.js";
import {operPlansControl} from "./operfield.js";
import {operListControl, operatorSuggest} from "./operlistfield.js";
import {jsonEqual} from "./paths.js";
import {plainInline, plainLines} from "./readonly.js";
import {askBefore, clipDuration, durationParts, enumIndex, fieldMap, fieldValue, fieldVisible, formatFieldText, orderedRows, orderedValue, parseFieldText, readDuration, rollDuration, toggleMulti, writeDerived, writeField} from "./schema.js";
import {dropParts, dropStock, stageNote, visibleStages} from "./stages.js";
import {config, infoDoc, infoEvents, optionEvents, optionsDoc, optionsFrom} from "./store.js";
import {suggestList} from "./suggest.js";
import {confirmDialog} from "./ui.js";

const HELP_INLINE_MAX = 90;

function helpElement(field) {
  const text = L(field.help);
  if (!text) return null;
  if (!text.includes("\n") && text.length <= HELP_INLINE_MAX) return h("p", {class: "help", text});
  // Long help: a one-line preview that opens into the full text (line breaks kept).
  const preview = text.replace(/\s*\n\s*/g, " ").trim();
  return h("details", {class: "help"}, h("summary", {}, h("span", {class: "help-preview", text: preview})), h("div", {class: "help-more", text}));
}

function optionLabel(option) {
  return L(option.label, typeof option.value === "string" ? option.value : JSON.stringify(option.value));
}

// A stored value no option has, as text (DESIGN 6.1): a string as it is, anything else written out, never as JSON.
function rawText(value) {
  return typeof value === "string" ? value : plainInline(value, true);
}

// Suggestions for string / list kinds: static `options` plus the dynamic `options_from` source.
function datalistFor(field) {
  if (!field.options && !field.options_from) return null;
  const list = h("datalist", {id: nextId("dl")});
  const seen = new Set();
  const add = (value, label) => {
    const text = rawText(value);
    if (seen.has(text)) return;
    seen.add(text);
    const option = h("option", {value: text});
    if (label && label !== text) option.textContent = label;
    list.append(option);
  };
  for (const option of field.options || []) add(option.value, optionLabel(option));
  if (field.options_from) optionsFrom(field.options_from).then((options) => options.forEach((option) => add(option.value, typeof option.label === "string" ? option.label : L(option.label))));
  return list;
}

function daysText(days) {
  return (days || []).map(weekdayName).join(lang() === "zh" ? "、" : ", ");
}

function reasonText(reason, minimum) {
  return t(`stages.reason.${reason}`, {version: minimum || ""});
}

// The text next to a suggested stage code: event name, or the permanent stage's label (its tip when the label is
// only the code), plus when it opens if it is not open now.
function stageText(entry) {
  if (entry.kind === "event") {
    if (entry.usable === false) return [entry.event, t("stages.unusable", {reason: reasonText(entry.reason, entry.minimum_required)})].filter(Boolean).join(" · ");
    return entry.open ? entry.event : [entry.event, t("stages.opens_at", {time: formatTime(entry.start)})].filter(Boolean).join(" · ");
  }
  const label = L(entry.label, entry.value);
  const base = label !== entry.value ? label : L(entry.tip);
  return entry.open ? base : [base, t("stages.open_days", {days: daysText(entry.days)})].filter(Boolean).join(" · ");
}

function noteText(value, note) {
  if (note.kind === "closed_today") return t("stages.note.closed_today", {stage: value, days: daysText(note.days)});
  if (note.kind === "not_started") return t("stages.note.not_started", {stage: value, time: formatTime(note.start)});
  if (note.kind === "unusable") return t("stages.note.unusable", {stage: value, reason: reasonText(note.reason, note.minimum)});
  return t("stages.note.event_ended", {stage: value});
}

// `options_from: stages` (DESIGN 6.4): suggestions that follow ui.hide_closed_stages, each with the depot stock of
// what it drops at the end of its row, the checkbox that switches it (a UI setting in config.json, never a task
// param), the line with what the value drops and how many are in stock, and a note when the value will not work today.
// The note is a warning only. The source is fetched again (when stale, see store.js) whenever the input gets focus, at
// once when the client type changes, since the form stays open while another view is shown, and when the stock or the
// stage table's drops have changed. Returns the list and its arrow for the input's container plus the rows that go under it.
function stageControls(field, input) {
  const drops = h("p", {class: "field-drops", hidden: true});
  const note = h("p", {class: "field-note", hidden: true, attrs: {"aria-live": "polite"}});
  const boxId = nextId("hide");
  const box = h("input", {type: "checkbox", id: boxId, checked: !(config.doc.ui && config.doc.ui.hide_closed_stages === false)});
  const toggle = h("label", {class: "check check-small field-extra", htmlFor: boxId}, box, h("span", {i18n: "stages.hide_closed"}));
  let doc = null;
  const rows = () => {
    const seen = new Set();
    const result = [];
    const add = (value, text, stock) => {
      if (seen.has(value)) return;
      seen.add(value);
      result.push({value, text: text !== value ? text : "", end: stock, endTitle: stock ? `${t("stages.inventory")} ${stock}` : ""});
    };
    for (const entry of visibleStages(doc, box.checked)) add(entry.value, stageText(entry), dropStock(doc, entry.value));
    for (const option of field.options || []) add(rawText(option.value), optionLabel(option), "");
    return result;
  };
  const suggest = suggestList(input, rows);
  const renderNote = () => {
    // Each part of the line is kept whole where it wraps, so a narrow screen breaks it between items.
    const parts = dropParts(doc, input.value) || [];
    drops.hidden = !parts.length;
    drops.replaceChildren(...parts.flatMap((part, index) => [...(index ? [" "] : []), h("span", {class: "drop-part", text: part})]));
    const found = stageNote(doc, input.value);
    note.hidden = !found;
    note.textContent = found ? noteText(input.value, found) : "";
  };
  box.addEventListener("change", () => {
    config.patch({ui: {hide_closed_stages: box.checked}});
    suggest.refresh();
  });
  input.addEventListener("input", renderNote);
  const refresh = () =>
    optionsDoc(field.options_from).then((loaded) => {
      if (loaded === doc) return;
      doc = loaded;
      suggest.refresh();
      renderNote();
    });
  input.addEventListener("focus", refresh);
  const off = optionEvents.on("stale", (source) => {
    if (!input.isConnected) off(); // this form is gone
    else if (source === field.options_from) refresh();
  });
  refresh();
  return {button: suggest.button, list: suggest.list, drops, note, toggle};
}

// A schema's `info` (DESIGN 6.1): one quiet line at the top of the form, empty and hidden until there is something to
// say, and changed in place when the server tells (store.js), so the form is never rebuilt for it.
function infoLine(name) {
  if (!knownInfo(name)) return null;
  const line = h("p", {class: "help form-info", hidden: true, attrs: {"aria-live": "polite"}});
  const render = (doc) => {
    const text = infoText(name, doc);
    line.hidden = !text;
    line.textContent = text;
  };
  infoDoc(name).then(render);
  const off = infoEvents.on("change", (changed, doc) => {
    if (!line.isConnected) off(); // this form is gone
    else if (changed === name) render(doc);
  });
  return line;
}

export class Form {
  // fields: the fields to show; allFields: every field of the same form (for show_if); getParams(): the live object;
  // help: a text about the whole form, above its first field; info: the name of a piece of information shown above it.
  constructor({fields, allFields, getParams, onChange, idPrefix = "f", help = null, info = null}) {
    this.fields = fields;
    this.byKey = fieldMap(allFields || fields);
    this.getParams = getParams;
    this.onChange = onChange;
    this.idPrefix = idPrefix;
    this.rows = [];
    // Field key -> shows the stored value again in place (refreshField).
    this.syncs = new Map();
    this.el = h("div", {class: "form"});
    const line = info ? infoLine(info) : null;
    if (line) this.el.append(line);
    const intro = L(help);
    if (intro) this.el.append(h("p", {class: "help form-help", text: intro}));
    for (const field of fields) {
      if (field.from) continue; // derived from another field (`from`), written with it, never shown
      const row = this.renderField(field);
      // `beside`: in the row of the tick box it belongs to, its help and error under that row.
      const box = field.beside ? this.rows.find((other) => other.field.key === field.beside && other.field.kind === "bool") : null;
      this.rows.push({field, row});
      if (box) {
        row.classList.add("field-beside");
        box.row.classList.add("has-beside");
      }
      (box ? box.row : this.el).append(row);
    }
    this.refreshVisibility();
  }

  refreshVisibility() {
    const params = this.getParams();
    for (const {field, row} of this.rows) row.hidden = !fieldVisible(field, params, this.byKey);
  }

  write(field, value) {
    const params = this.getParams();
    writeField(params, field, value);
    writeDerived(params, this.byKey, field);
    this.refreshVisibility();
    this.onChange(field);
  }

  value(field) {
    return fieldValue(field, this.getParams());
  }

  // Show the stored value of `key` again after something else changed it (the next base plan, DESIGN 9.6), without
  // rebuilding the form, so another field being typed in keeps its text and focus. Number and duration fields only; false otherwise.
  refreshField(key) {
    const sync = this.syncs.get(key);
    if (!sync) return false;
    sync();
    this.refreshVisibility();
    return true;
  }

  renderField(field) {
    const id = nextId(this.idPrefix);
    const label = L(field.label, field.key);
    const help = helpElement(field);
    const error = h("p", {class: "field-error", hidden: true, attrs: {"aria-live": "polite"}});
    const showError = (result) => {
      error.hidden = result.ok;
      error.textContent = result.ok ? "" : t(result.error, result.vars);
    };
    const row = h("div", {class: ["field", `field-${field.kind}`], dataset: {key: field.key}});
    const add = (...nodes) => append(row, nodes); // skips the null help / datalist

    switch (field.kind) {
      case "bool": {
        const input = h("input", {type: "checkbox", id, checked: this.value(field) === true});
        input.addEventListener("change", () => this.write(field, input.checked));
        add(h("label", {class: "check", htmlFor: id, title: field.key}, input, h("span", {text: label})), help);
        return row;
      }
      case "enum": {
        const select = h("select", {id, class: "input"});
        const current = this.value(field);
        const index = enumIndex(field, current);
        if (index < 0) select.append(h("option", {value: "custom", text: t("form.current_value", {value: rawText(current)})}));
        (field.options || []).forEach((option, optionIndex) => select.append(h("option", {value: String(optionIndex), text: optionLabel(option)})));
        select.value = index < 0 ? "custom" : String(index);
        select.addEventListener("change", () => {
          if (select.value === "custom") return;
          // Option values keep their JSON type (number, boolean or string).
          this.write(field, field.options[Number(select.value)].value);
        });
        add(this.labelFor(id, label, field), h("div", {class: "field-control"}, select), help);
        return row;
      }
      case "duration": {
        // Hours and minutes in two boxes that roll as the GUI's do (DESIGN 6.1): the arrows beside a box, and the arrow
        // keys in it, go one hour or one `step` of minutes up or down and roll over at the ends; a typed time outside
        // the limits is clipped to them. What is stored is always a time the field allows, so there is no error to show.
        const stored = () => {
          const value = this.value(field);
          return Number.isSafeInteger(value) && value >= 0 ? value : null;
        };
        const box = (boxId, labelKey) => h("input", {type: "text", id: boxId, class: "input input-spin", inputMode: "numeric", autocomplete: "off", spellcheck: false, maxLength: 9, i18nLabel: labelKey});
        const hours = box(id, "form.hours");
        const minutes = box(nextId(this.idPrefix), "form.minutes");
        const show = () => {
          [hours.value, minutes.value] = durationParts(stored());
        };
        const set = (value) => {
          if (value !== null && value !== stored()) this.write(field, value);
        };
        const step = (delta) => {
          set(rollDuration(field, (stored() ?? clipDuration(field, typeof field.default === "number" ? field.default : 0)) + delta));
          show();
        };
        const part = (input, delta, upKey, downKey) => {
          // Typing stores every time the boxes spell, without touching their text; leaving a box shows the time as stored.
          input.addEventListener("input", () => set(readDuration(field, hours.value, minutes.value)));
          input.addEventListener("change", show);
          input.addEventListener("keydown", (event) => {
            if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
            event.preventDefault();
            step(event.key === "ArrowUp" ? delta : -delta);
          });
          return h("span", {class: "duration-part"}, input, iconButton("up", upKey, () => step(delta)), iconButton("down", downKey, () => step(-delta)));
        };
        show();
        this.syncs.set(field.key, () => {
          // A time being typed that is not one yet stays.
          if ((document.activeElement === hours || document.activeElement === minutes) && readDuration(field, hours.value, minutes.value) === null) return;
          show();
        });
        const labelEl = this.labelFor(id, label, field);
        labelEl.id = `${id}-label`;
        const control = h(
          "div",
          {class: "field-control duration", attrs: {role: "group", "aria-labelledby": labelEl.id}},
          part(hours, 60, "form.hours_up", "form.hours_down"),
          h("span", {class: "duration-colon", text: ":", attrs: {"aria-hidden": "true"}}),
          part(minutes, typeof field.step === "number" && field.step > 0 ? field.step : 1, "form.minutes_up", "form.minutes_down"),
        );
        add(labelEl, control, help);
        return row;
      }
      case "int":
      case "float": {
        const input = h("input", {type: "number", id, class: "input input-number", value: formatFieldText(field, this.value(field)), inputMode: field.kind === "int" ? "numeric" : "decimal"});
        if (typeof field.min === "number") input.min = String(field.min);
        if (typeof field.max === "number") input.max = String(field.max);
        input.step = typeof field.step === "number" ? String(field.step) : field.kind === "int" ? "1" : "any";
        const placeholder = L(field.placeholder);
        if (placeholder) input.placeholder = placeholder;
        const commit = (final) => {
          const result = parseFieldText(field, input.value);
          input.setAttribute("aria-invalid", String(!result.ok));
          if (result.ok) {
            showError(result);
            this.write(field, result.value);
          } else if (final) {
            showError(result);
          }
        };
        input.addEventListener("input", () => commit(false));
        input.addEventListener("change", () => commit(true));
        this.syncs.set(field.key, () => {
          // A number being typed that is not one yet stays; the user's next valid one is stored over the new value.
          if (document.activeElement === input && !parseFieldText(field, input.value).ok) return;
          input.value = formatFieldText(field, this.value(field));
          input.setAttribute("aria-invalid", "false");
          showError({ok: true});
        });
        add(this.labelFor(id, label, field), h("div", {class: "field-control"}, input), error, help);
        return row;
      }
      case "string": {
        const input = h("input", {type: "text", id, class: "input", value: formatFieldText(field, this.value(field)), autocomplete: "off", spellcheck: false});
        const placeholder = L(field.placeholder);
        if (placeholder) input.placeholder = placeholder;
        input.addEventListener("input", () => this.write(field, input.value));
        if (field.options_from === "operators") {
          const suggest = operatorSuggest(input);
          add(this.labelFor(id, label, field), h("div", {class: "field-control suggest-wrap"}, input, suggest.button, suggest.list), help);
          return row;
        }
        if (field.options_from === "stages") {
          const stages = stageControls(field, input);
          add(this.labelFor(id, label, field), h("div", {class: "field-control suggest-wrap"}, input, stages.button, stages.list), stages.drops, stages.note, stages.toggle, help);
          return row;
        }
        const list = datalistFor(field);
        if (list) input.setAttribute("list", list.id);
        add(this.labelFor(id, label, field), h("div", {class: "field-control"}, input, list), help);
        return row;
      }
      case "text":
      case "list":
      case "int_list": {
        const area = h("textarea", {id, class: "input", rows: 3, value: formatFieldText(field, this.value(field)), spellcheck: false});
        const placeholder = L(field.placeholder) || (field.kind === "list" || field.kind === "int_list" ? t("form.one_per_line") : "");
        if (placeholder) area.placeholder = placeholder;
        const commit = (final) => {
          const result = parseFieldText(field, area.value);
          area.setAttribute("aria-invalid", String(!result.ok));
          if (result.ok) {
            showError(result);
            this.write(field, result.value);
          } else if (final) {
            showError(result);
          }
        };
        area.addEventListener("input", () => commit(false));
        area.addEventListener("change", () => commit(true));
        const control = h("div", {class: "field-control"}, area);
        if (field.kind === "list" && (field.options || field.options_from)) control.append(this.listAdder(field, area));
        add(this.labelFor(id, label, field), control, error, help);
        return row;
      }
      case "multi": {
        const group = h("div", {class: "checks"});
        (field.options || []).forEach((option) => {
          const chosen = this.value(field);
          const box = h("input", {type: "checkbox", checked: Array.isArray(chosen) && chosen.some((value) => jsonEqual(value, option.value))});
          box.addEventListener("change", async () => {
            // An option with `ask` is ticked only once the reader has confirmed it; 取消, the default, leaves it unticked.
            const ask = askBefore(field, this.value(field), option.value, box.checked);
            if (ask) {
              box.checked = false;
              const ok = await confirmDialog({title: optionLabel(option), message: L(ask), okKey: "btn.enable", safe: "cancel"});
              if (!ok || !box.isConnected) return;
              box.checked = true;
            }
            this.write(field, toggleMulti(field, this.value(field), option.value, box.checked));
          });
          group.append(h("label", {class: "check"}, box, h("span", {text: optionLabel(option)})));
        });
        add(h("div", {class: "field-label", id: `${id}-label`, text: label, title: field.key}), h("div", {class: "field-control", attrs: {role: "group", "aria-labelledby": `${id}-label`}}, group), help);
        return row;
      }
      case "ordered_multi": {
        add(h("div", {class: "field-label", id: `${id}-label`, text: label, title: field.key}), h("div", {class: "field-control", attrs: {role: "group", "aria-labelledby": `${id}-label`}}, this.orderedList(field)), help);
        return row;
      }
      case "oper_plans": {
        // The 干员培养 plan list (DESIGN 6.5); help first, since the list below it can be long.
        const control = operPlansControl(field, {id, labelId: `${id}-label`, value: () => this.value(field), write: (value) => this.write(field, value)});
        add(h("div", {class: "field-label", id: `${id}-label`, text: label, title: field.key}), help, control);
        return row;
      }
      case "oper_skills":
      case "oper_support": {
        // Operators with a skill or 助战 each (DESIGN 6.6); help first, as for the plan list.
        const control = operListControl(field, {id, labelId: `${id}-label`, value: () => this.value(field), write: (value) => this.write(field, value)});
        add(h("div", {class: "field-label", id: `${id}-label`, text: label, title: field.key}), help, control);
        return row;
      }
      case "drops": {
        // 指定材料 (DESIGN 6.7): one material and its quantity.
        const drops = dropsControl(field, {id, value: () => this.value(field), write: (value) => this.write(field, value)});
        add(this.labelFor(id, label, field), drops.control, drops.error, drops.note, help);
        return row;
      }
      case "readonly": {
        // Shown, never edited: the stored value as plain text.
        const lines = plainLines(this.value(field));
        add(h("div", {class: "field-label", text: label, title: field.key}), h("div", {class: "field-control readonly-value"}, lines.length ? lines.map((line) => h("div", {text: line})) : h("span", {class: "muted", text: "—"})), help);
        return row;
      }
      default: {
        add(this.labelFor(id, label, field), h("p", {class: "help", text: `${field.kind}?`}));
        return row;
      }
    }
  }

  labelFor(id, text, field) {
    return h("label", {class: "field-label", htmlFor: id, title: field.key, text});
  }

  // For `list` kinds with suggestions: pick one from a datalist and append it as a new line.
  listAdder(field, area) {
    const list = datalistFor(field);
    const input = h("input", {type: "text", class: "input", autocomplete: "off", i18nPlaceholder: "form.pick_suggestion"});
    input.setAttribute("list", list.id);
    const add = () => {
      const value = input.value.trim();
      if (!value) return;
      area.value = area.value.replace(/\s*$/, "") + (area.value.trim() ? "\n" : "") + value;
      input.value = "";
      area.dispatchEvent(new Event("input"));
      area.dispatchEvent(new Event("change"));
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        add();
      }
    });
    return h("div", {class: "list-adder"}, input, list, h("button", {type: "button", class: "btn btn-small", i18n: "btn.add", on: {click: add}}));
  }

  orderedList(field) {
    const list = h("ol", {class: "ordered"});
    let rows = orderedRows(field, this.value(field));
    const commit = () => this.write(field, orderedValue(rows));
    const render = (focusIndex = -1, focusSelector = ".grip") => {
      list.replaceChildren();
      rows.forEach((entry, index) => {
        const box = h("input", {type: "checkbox", checked: entry.checked});
        box.addEventListener("change", () => {
          entry.checked = box.checked;
          commit();
        });
        const text = entry.label ? L(entry.label) : rawText(entry.value);
        const up = h("button", {type: "button", class: "icon-btn", i18nLabel: "btn.move_up", i18nTitle: "btn.move_up", disabled: index === 0}, icon("up", 14));
        const down = h("button", {type: "button", class: "icon-btn", i18nLabel: "btn.move_down", i18nTitle: "btn.move_down", disabled: index === rows.length - 1}, icon("down", 14));
        up.addEventListener("click", () => move(index, index - 1, ".icon-btn:first-of-type"));
        down.addEventListener("click", () => move(index, index + 1, ".icon-btn:last-of-type"));
        const grip = h("button", {type: "button", class: "grip", i18nLabel: "btn.drag", i18nTitle: "btn.drag"}, icon("grip", 14));
        list.append(h("li", {class: ["ordered-row", !entry.checked && "off"]}, grip, h("label", {class: "check"}, box, h("span", {text})), h("span", {class: "spacer"}), up, down));
      });
      if (focusIndex >= 0 && list.children[focusIndex]) list.children[focusIndex].querySelector(focusSelector)?.focus();
    };
    const move = (from, to, focusSelector) => {
      if (to < 0 || to >= rows.length) return;
      rows = moveItem(rows, from, to);
      render(to, focusSelector);
      commit();
    };
    makeSortable(list, {item: ".ordered-row", handle: ".grip", onMove: (from, to) => move(from, to, ".grip")});
    render();
    return list;
  }
}

// Fields of one tab (`general` is the default tab).
export function fieldsOfTab(fields, tab) {
  return (fields || []).filter((field) => (field.tab || "general") === tab);
}
