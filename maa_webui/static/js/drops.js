// 指定材料 of 理智作战 (`drops`, DESIGN 6.7): MaaCore's `drops` is {"<item id>": <count>}; the GUI offers one material
// and a quantity. A stored value the control cannot show (several materials, an id it does not offer, a count that is no
// whole number from 1 up, anything else the old JSON box took) is kept as it is and named, never rewritten. Pure: no
// DOM, so tests/js/ can run it under node. `items` is GET /api/options/items' list, or null.

import {L} from "./i18n.js";
import {isObject} from "./paths.js";
import {plainInline} from "./readonly.js";

// The quantity: 1 to 999999 (the GUI's box goes up to 1145141919; a stored count above ours is kept and shown as it is).
export const DROP_MIN = 1;
export const DROP_MAX = 999999;

export function validCount(count) {
  return Number.isInteger(count) && count >= DROP_MIN && count <= DROP_MAX;
}

// The stored value -> {state: "none"}, {state: "one", id, count} or {state: "kept"}. Absent, null and {} choose nothing.
export function readDrops(value, items) {
  if (value === undefined || value === null || (isObject(value) && !Object.keys(value).length)) return {state: "none"};
  if (isObject(value)) {
    const entries = Object.entries(value);
    const [id, count] = entries[0];
    if (entries.length === 1 && validCount(count) && (items || []).some((item) => item.value === id)) return {state: "one", id, count};
  }
  return {state: "kept"};
}

// The value to store: the material and its quantity, or null (nothing chosen: the key is dropped, nothing is sent).
export function dropsValue(id, count) {
  return id ? {[id]: count} : null;
}

// A material's name in the page's language, else its id.
export function itemName(items, id) {
  const item = (items || []).find((entry) => entry.value === id);
  return item ? L(item.label, id) : id;
}

// The text of a kept value: materials by name with their counts, anything else as plain text.
export function keptText(value, items) {
  if (isObject(value)) return Object.entries(value).map(([id, count]) => `${itemName(items, id)} × ${plainInline(count, true)}`).join(", ");
  return plainInline(value);
}
