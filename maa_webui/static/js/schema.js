// Pure field logic for the form renderer (DESIGN 6.1): current values, `show_if`, `omit`, text parsing and
// the params <-> form round trip. No DOM here, so tests/js/ can run it under node.

import {clone, deletePath, getPath, hasPath, isObject, jsonEqual, setPath} from "./paths.js";

export function fieldMap(fields) {
  const map = new Map();
  for (const field of fields || []) map.set(field.key, field);
  return map;
}

function defaultOf(field) {
  return field && field.default !== undefined ? clone(field.default) : null;
}

// The value the form shows: the stored one, or the field's default when the key is absent.
export function fieldValue(field, params) {
  return hasPath(params, field.key) ? getPath(params, field.key) : defaultOf(field);
}

// `show_if` (DESIGN 6.1), mirroring render.condition_true: an absent key takes its field's default.
export function conditionTrue(cond, params, byKey) {
  if (!isObject(cond)) return true;
  if ("all" in cond) return (Array.isArray(cond.all) ? cond.all : []).every((sub) => conditionTrue(sub, params, byKey));
  if ("any" in cond) return (Array.isArray(cond.any) ? cond.any : []).some((sub) => conditionTrue(sub, params, byKey));
  const key = cond.key;
  if (typeof key !== "string") return true;
  let value;
  if (hasPath(params, key)) value = getPath(params, key);
  else value = byKey && byKey.has(key) ? defaultOf(byKey.get(key)) : null;
  if ("eq" in cond) return jsonEqual(value, cond.eq);
  if ("ne" in cond) return !jsonEqual(value, cond.ne);
  if ("in" in cond && Array.isArray(cond.in)) return cond.in.some((option) => jsonEqual(value, option));
  return true;
}

export function fieldVisible(field, params, byKey) {
  return !field.show_if || conditionTrue(field.show_if, params, byKey);
}

export function isEmptyValue(value) {
  return value === "" || value === null || value === undefined || (Array.isArray(value) && value.length === 0);
}

// Whether saving `value` drops the key instead (`omit`: never | empty | default).
export function isOmitted(field, value) {
  const omit = field.omit || "never";
  if (omit === "empty") return isEmptyValue(value);
  if (omit === "default") return jsonEqual(value, field.default === undefined ? null : field.default);
  return false;
}

// Write one field into params (in place). Only the field's own key is touched; everything else stays.
export function writeField(params, field, value) {
  if (isOmitted(field, value)) deletePath(params, field.key);
  else setPath(params, field.key, clone(value));
  return params;
}

export function formValues(fields, params) {
  const values = {};
  for (const field of fields || []) values[field.key] = fieldValue(field, params);
  return values;
}

// The reverse of formValues: a copy of params with every field written, unknown keys kept as they were.
export function applyFormValues(params, fields, values) {
  const result = clone(isObject(params) ? params : {});
  for (const field of fields || []) {
    if (Object.prototype.hasOwnProperty.call(values, field.key)) writeField(result, field, values[field.key]);
  }
  return result;
}

const INT_RE = /^[-+]?\d+$/;

function rangeError(field, number) {
  if (typeof field.min === "number" && number < field.min) return {ok: false, error: "form.err_min", vars: {min: field.min}};
  if (typeof field.max === "number" && number > field.max) return {ok: false, error: "form.err_max", vars: {max: field.max}};
  return null;
}

// Text of a text-like control -> stored value. Returns {ok, value} or {ok: false, error: i18n key, vars}.
export function parseFieldText(field, text) {
  const raw = text === undefined || text === null ? "" : String(text);
  const trimmed = raw.trim();
  switch (field.kind) {
    case "int": {
      if (!INT_RE.test(trimmed)) return {ok: false, error: "form.err_int"};
      const number = Number(trimmed);
      if (!Number.isSafeInteger(number)) return {ok: false, error: "form.err_int"};
      return rangeError(field, number) || {ok: true, value: number};
    }
    case "float": {
      const number = trimmed === "" ? NaN : Number(trimmed);
      if (!Number.isFinite(number)) return {ok: false, error: "form.err_number"};
      return rangeError(field, number) || {ok: true, value: number};
    }
    case "list":
      return {ok: true, value: raw.split(/\r?\n/).map((line) => line.trim()).filter((line) => line !== "")};
    case "int_list": {
      const lines = raw.split(/\r?\n/).map((line) => line.trim()).filter((line) => line !== "");
      const values = [];
      for (const [index, line] of lines.entries()) {
        if (!INT_RE.test(line) || !Number.isSafeInteger(Number(line))) return {ok: false, error: "form.err_int_line", vars: {line: index + 1}};
        values.push(Number(line));
      }
      return {ok: true, value: values};
    }
    case "json": {
      if (trimmed === "") return {ok: true, value: null};
      try {
        return {ok: true, value: JSON.parse(trimmed)};
      } catch (error) {
        return {ok: false, error: "form.err_json", vars: {detail: error.message}};
      }
    }
    default:
      return {ok: true, value: raw};
  }
}

// Stored value -> text of a text-like control.
export function formatFieldText(field, value) {
  switch (field.kind) {
    case "int":
    case "float":
      return typeof value === "number" ? String(value) : value === null || value === undefined ? "" : String(value);
    case "list":
    case "int_list":
      if (Array.isArray(value)) return value.map((item) => (typeof item === "string" ? item : JSON.stringify(item))).join("\n");
      return value === null || value === undefined ? "" : JSON.stringify(value);
    case "json":
      return value === null || value === undefined ? "" : JSON.stringify(value, null, 2);
    default:
      return value === null || value === undefined ? "" : typeof value === "string" ? value : JSON.stringify(value);
  }
}

// `multi`: toggle one option; the result is in option order, values the options do not know are kept at the end.
export function toggleMulti(field, current, optionValue, checked) {
  const list = Array.isArray(current) ? current : [];
  const options = (field.options || []).map((option) => option.value);
  const chosen = options.filter((value) => (jsonEqual(value, optionValue) ? checked : list.some((item) => jsonEqual(item, value))));
  const unknown = list.filter((item) => !options.some((value) => jsonEqual(value, item)));
  return [...chosen, ...unknown];
}

// `ask` of a `multi` option (DESIGN 6.1): the text to confirm before that option is ticked; null when the change asks
// nothing (unticking, an option already chosen, an option without one).
export function askBefore(field, current, optionValue, checked) {
  if (!checked) return null;
  if (Array.isArray(current) && current.some((item) => jsonEqual(item, optionValue))) return null;
  const option = (field.options || []).find((item) => jsonEqual(item.value, optionValue));
  return option && option.ask ? option.ask : null;
}

// `from` (DESIGN 6.1): the value of a field derived from another `multi` field, its source's values that are among its
// own options, in option order. Mirrors render.derived_value.
export function derivedValue(field, source) {
  const chosen = Array.isArray(source) ? source : [];
  return (field.options || []).map((option) => option.value).filter((value) => chosen.some((item) => jsonEqual(item, value))).map(clone);
}

// After `source` was written: write every field of `byKey` derived from it, in place, so the stored task stays in step.
export function writeDerived(params, byKey, source) {
  for (const field of byKey.values()) {
    if (field !== source && field.from === source.key) writeField(params, field, derivedValue(field, fieldValue(source, params)));
  }
  return params;
}

// `ordered_multi`: rows to show, chosen values first in their stored order (unknown ones too), then the rest in option order.
export function orderedRows(field, current) {
  const list = Array.isArray(current) ? current : [];
  const rows = [];
  for (const value of list) {
    if (rows.some((row) => jsonEqual(row.value, value))) continue;
    const option = (field.options || []).find((item) => jsonEqual(item.value, value));
    rows.push({value, label: option ? option.label : null, checked: true});
  }
  for (const option of field.options || []) {
    if (!rows.some((row) => jsonEqual(row.value, option.value))) rows.push({value: option.value, label: option.label, checked: false});
  }
  return rows;
}

export function orderedValue(rows) {
  return rows.filter((row) => row.checked).map((row) => clone(row.value));
}

// `enum`: index of the option matching `value`, or -1 when the stored value is not an option.
export function enumIndex(field, value) {
  return (field.options || []).findIndex((option) => jsonEqual(option.value, value));
}

// Config documents (DESIGN 3) take partial updates: sections merge key by key, `niuza.options` per entry, lists
// are replaced. `keepNull` keeps `null` entries of niuza.options (a pending patch that deletes an entry).
export function mergeConfig(base, partial, keepNull = false) {
  const merged = clone(isObject(base) ? base : {});
  for (const [key, value] of Object.entries(partial || {})) {
    if (isObject(merged[key]) && isObject(value)) {
      const section = merged[key];
      for (const [sub, subValue] of Object.entries(value)) {
        if (key === "niuza" && sub === "options" && isObject(subValue) && isObject(section.options)) {
          for (const [entry, options] of Object.entries(subValue)) {
            if (options === null && !keepNull) delete section.options[entry];
            else section.options[entry] = clone(options);
          }
        } else {
          section[sub] = clone(subValue);
        }
      }
    } else {
      merged[key] = clone(value);
    }
  }
  return merged;
}

// A partial config update for one dot path, e.g. ("connection.address", "x") -> {connection: {address: "x"}}.
export function configPatch(path, value) {
  const patch = {};
  setPath(patch, path, clone(value));
  return patch;
}
