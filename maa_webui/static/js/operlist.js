// Lists of operators with one setting each (DESIGN 6.6): `oper_skills`, rows of {"name", "skill"} (自动战斗's 追加自定干员,
// MaaCore's user_additional), and `oper_support`, rows of {"name", "use_support"} (自动肉鸽's 开局干员列表, MaaCore's
// core_char_list, at most three). Stored rows <-> rows of the form; a stored row the form cannot show is kept as it is.
// Pure: no DOM, so tests/js/ can run it under node. `operators` is GET /api/options/operators' list, or null.

import {isObject} from "./paths.js";
import {limitsOf} from "./operplans.js";

// The setting of a row, and the keys a row may hold (the GUI also writes `module` into user_additional; MaaCore ignores it).
export const EXTRA = {oper_skills: "skill", oper_support: "use_support"};
const KEYS = {oper_skills: new Set(["name", "skill", "module"]), oper_support: new Set(["name", "use_support"])};
// MaaCore recruits three starting operators: the 1st, 2nd and 3rd recruitment.
export const MAX_ROWS = {oper_support: 3};

function extraValid(kind, value) {
  if (value === undefined) return true;
  return kind === "oper_skills" ? Number.isInteger(value) && value >= 0 && value <= 3 : typeof value === "boolean";
}

// One stored row -> {item, note, vars, op}. `note` is null for a row the form shows, else why it is kept as it is:
// not an object, a key the row does not take, no name, a setting of the wrong type or outside 0 to 3. `op` is the
// operator of the list with that (Chinese) name; a name the list does not hold stays editable (`unlisted`).
export function readItem(item, kind, operators) {
  if (!isObject(item)) return {item, note: "not_object", vars: {}, op: null};
  const extra = Object.keys(item).find((key) => !KEYS[kind].has(key));
  if (extra !== undefined) return {item, note: "unknown_key", vars: {key: extra}, op: null};
  if (typeof item.name !== "string" || !item.name.trim()) return {item, note: "bad_name", vars: {}, op: null};
  if (!extraValid(kind, item[EXTRA[kind]])) return {item, note: "bad_setting", vars: {}, op: null};
  const named = (operators || []).filter((op) => op.name === item.name);
  return {item, note: null, vars: {}, op: named[0] || null, unlisted: Boolean(operators) && !named.length};
}

// The stored value as rows; `isList` false for a value that is not a list (kept, named, cleared only by 清空).
export function readItems(value, kind, operators) {
  if (!Array.isArray(value)) return {isList: false, rows: []};
  return {isList: true, rows: value.map((item) => readItem(item, kind, operators))};
}

// The skills a row offers: 0 (the in-game default) and the operator's skills by rarity (3 without data); `extra` is a
// stored one outside that, shown as the current value until it is changed.
export function skillChoices(row) {
  const count = row.op ? limitsOf(row.op).skills : 3;
  const values = Array.from({length: count + 1}, (_, index) => index);
  const current = Number.isInteger(row.item.skill) ? row.item.skill : 0;
  return {values, extra: values.includes(current) ? null : current};
}

// A new row for an operator of the list, with the GUI's defaults (skill 0, no support).
export function newItem(kind, op) {
  return kind === "oper_skills" ? {name: op.name, skill: 0} : {name: op.name, use_support: false};
}

// The row with its setting changed; every other key stays as stored.
export function setExtra(row, kind, value) {
  return {...row.item, [EXTRA[kind]]: value};
}

export function hasName(rows, name) {
  return rows.some((row) => !row.note && row.item.name === name);
}

// Whether two rows are operators of one class: MaaCore wants the three starting operators of different classes.
export function sameClass(rows) {
  const roles = rows.filter((row) => row.op).map((row) => row.op.role);
  return new Set(roles).size !== roles.length;
}

// Whether another row may be added (a list, below its maximum).
export function canAdd(kind, value) {
  return Array.isArray(value) && (MAX_ROWS[kind] === undefined || value.length < MAX_ROWS[kind]);
}
