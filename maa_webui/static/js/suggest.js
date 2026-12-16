// A suggestion list under a text input (the ARIA combobox pattern), for the Fight stage field (DESIGN 6.4) and the
// operator search of the 干员培养 plan list (6.5), in place of a <datalist>, whose rows cannot end with a muted text that
// is neither matched nor inserted. A click on the input or its arrow, or ArrowDown, shows every row; typing shows the
// rows whose value, description or other names contain the text. Picking a row puts its value into the input and fires
// `input`, as typing it would.

import {h, icon, nextId} from "./dom.js";

// Rows whose value, text or `keys` (other names, not shown) contain `query` (any case); all of them for an empty
// query. The muted text at the end of a row (a stage's stock, an operator's class) is not looked at.
export function matchRows(rows, query) {
  const needle = String(query || "").trim().toLowerCase();
  if (!needle) return rows;
  const has = (text) => typeof text === "string" && text.toLowerCase().includes(needle);
  return rows.filter((row) => has(row.value) || has(row.text) || (row.keys || []).some(has));
}

// `getRows()` gives [{value, text, end, endTitle, keys}]. Returns the arrow button and the list, which go into the
// input's container (position: relative), and `refresh()`, which redraws an open list with new rows. `labelKey` names
// the arrow button; `onPick(row)` runs after a row was picked (and its `input` event has fired).
export function suggestList(input, getRows, {labelKey = "stages.show_list", onPick = null} = {}) {
  const list = h("ul", {id: nextId("sl"), class: "suggest", hidden: true, attrs: {role: "listbox"}});
  const button = h("button", {type: "button", class: "suggest-button", tabIndex: -1, i18nLabel: labelKey, i18nTitle: labelKey}, icon("down", 14));
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("aria-controls", list.id);
  let rows = [];
  let active = -1;
  let query = "";
  let picking = false;

  const setActive = (index) => {
    active = index;
    [...list.children].forEach((item, position) => {
      item.classList.toggle("active", position === index);
      item.setAttribute("aria-selected", String(position === index));
    });
    const current = list.children[index];
    if (current) {
      input.setAttribute("aria-activedescendant", current.id);
      current.scrollIntoView({block: "nearest"});
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  };
  // Below the input, or above it when there is more room there, and never past the scrolling box it sits in.
  const place = () => {
    const box = input.getBoundingClientRect();
    let top = 0;
    let bottom = window.innerHeight;
    for (let element = list.parentElement; element; element = element.parentElement) {
      if (!/(auto|scroll|hidden)/.test(getComputedStyle(element).overflowY)) continue;
      const rect = element.getBoundingClientRect();
      top = Math.max(top, rect.top);
      bottom = Math.min(bottom, rect.bottom);
    }
    const below = bottom - box.bottom - 6;
    const above = box.top - top - 6;
    const up = below < 180 && above > below;
    list.classList.toggle("suggest-up", up);
    list.style.maxHeight = `${Math.max(96, Math.min(320, up ? above : below))}px`;
  };
  const show = (visible) => {
    list.hidden = !visible;
    input.setAttribute("aria-expanded", String(visible));
    if (visible) place();
  };
  const pick = (row) => {
    show(false);
    picking = true;
    input.value = row.value;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    picking = false;
    if (onPick) onPick(row);
  };
  const render = () => {
    const keep = rows[active] ? rows[active].value : null;
    rows = matchRows(getRows(), query);
    list.replaceChildren(
      ...rows.map((row) =>
        h(
          "li",
          {id: nextId("so"), attrs: {role: "option", "aria-selected": "false"}, on: {click: () => pick(row)}},
          h("span", {class: "suggest-value", text: row.value}),
          row.text ? h("span", {class: "suggest-text", text: row.text}) : null,
          row.end ? h("span", {class: "suggest-end", text: row.end, title: row.endTitle || ""}) : null,
        ),
      ),
    );
    show(rows.length > 0);
    setActive(rows.findIndex((row) => row.value === keep));
  };
  const open = (text) => {
    query = text;
    active = -1;
    render();
  };

  // The input keeps the focus while the list is used with the mouse; a blur elsewhere closes it.
  list.addEventListener("mousedown", (event) => event.preventDefault());
  button.addEventListener("mousedown", (event) => event.preventDefault());
  button.addEventListener("click", () => {
    if (!list.hidden) return show(false);
    input.focus();
    open("");
  });
  input.addEventListener("click", () => list.hidden && open(""));
  input.addEventListener("input", () => picking || open(input.value));
  input.addEventListener("blur", () => show(false));
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      if (list.hidden) open("");
      if (rows.length) setActive(active < 0 ? (step > 0 ? 0 : rows.length - 1) : (active + step + rows.length) % rows.length);
    } else if (event.key === "Enter" && !list.hidden && rows[active]) {
      event.preventDefault();
      pick(rows[active]);
    } else if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      show(false);
    }
  });
  return {button, list, refresh: () => list.hidden || render()};
}
