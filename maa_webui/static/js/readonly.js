// A task of a type that cannot be added any more (`addable: false`: the three copilot types, 自定任务, 单步任务, 视频识别)
// shows what it sends to maa-cli as plain text, never as a form (DESIGN 6.1). Values are written out as text, not as
// JSON: lists one item per line, objects `key: value`. Pure: no DOM, so tests/js/ can run it under node.

import {L, t} from "./i18n.js";
import {getPath, hasPath, isObject} from "./paths.js";
import {fieldMap, fieldVisible, formatDuration, isOmitted} from "./schema.js";

const LINE_MAX = 300;
const LINES_MAX = 60;

function cut(text) {
  return text.length > LINE_MAX ? `${text.slice(0, LINE_MAX - 1)}…` : text;
}

// One value on one line: a string as it is, a list `a, b`, an object `key: value; key: value`, nested ones in brackets.
export function plainInline(value, nested = false) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "object") return String(value);
  if (Array.isArray(value)) {
    const text = value.map((item) => plainInline(item, true)).join(", ");
    return nested ? `[${text}]` : text;
  }
  const text = Object.entries(value)
    .map(([key, item]) => `${key}: ${plainInline(item, true)}`)
    .join("; ");
  return nested ? `(${text})` : text;
}

// A value as lines of text: a list one item per line, an object one key per line, a string by its own lines.
export function plainLines(value) {
  let lines;
  if (value === null || value === undefined) lines = [];
  else if (Array.isArray(value)) lines = value.map((item) => plainInline(item, true));
  else if (isObject(value)) lines = Object.entries(value).map(([key, item]) => `${key}: ${plainInline(item, true)}`);
  else lines = String(value).split(/\r?\n/);
  const shown = lines.slice(0, LINES_MAX).map(cut);
  if (lines.length > LINES_MAX) shown.push("…");
  return shown;
}

function optionText(field, value) {
  const option = (field.options || []).find((item) => JSON.stringify(item.value) === JSON.stringify(value));
  return option ? L(option.label, String(value)) : null;
}

function operatorLine(item, extra) {
  if (!isObject(item) || typeof item.name !== "string") return plainInline(item, true);
  if (extra === "skill") return Number.isInteger(item.skill) && item.skill > 0 ? `${item.name} · ${t("copilot.skill_n", {n: item.skill})}` : item.name;
  if (extra === "use_support") return item.use_support === true ? `${item.name} · ${t("oper.support")}` : item.name;
  return plainInline(item, true);
}

// The text of one field's value, by its kind: tick boxes yes or no, choices by their labels, operator rows by name.
export function valueLines(field, value) {
  switch (field.kind) {
    case "bool":
      return typeof value === "boolean" ? [t(value ? "form.yes" : "form.no")] : plainLines(value);
    case "enum": {
      const text = optionText(field, value);
      return text === null ? plainLines(value) : [text];
    }
    case "multi":
    case "ordered_multi":
      return Array.isArray(value) ? [value.map((item) => optionText(field, item) ?? plainInline(item, true)).join(", ")] : plainLines(value);
    case "oper_skills":
      return Array.isArray(value) ? value.map((item) => cut(operatorLine(item, "skill"))) : plainLines(value);
    case "oper_support":
      return Array.isArray(value) ? value.map((item) => cut(operatorLine(item, "use_support"))) : plainLines(value);
    case "duration":
      return Number.isSafeInteger(value) && value >= 0 ? [formatDuration(value)] : plainLines(value);
    case "drops":
      return isObject(value) ? Object.entries(value).map(([item, count]) => `${item} × ${plainInline(count, true)}`) : plainLines(value);
    default:
      return plainLines(value);
  }
}

// What a task sends, as rows of {key, label, lines}: its fields in schema order (both tabs), without those `show_if`
// hides and those `omit` drops, as the renderer does (DESIGN 5), then params no field names, under their own key.
export function readOnlyRows(schema, params) {
  const fields = (schema && schema.fields) || [];
  const byKey = fieldMap(fields);
  const stored = isObject(params) ? params : {};
  const rows = [];
  for (const field of fields) {
    if (field.from || !fieldVisible(field, stored, byKey) || !hasPath(stored, field.key)) continue;
    const value = getPath(stored, field.key);
    if (isOmitted(field, value)) continue;
    rows.push({key: field.key, label: L(field.label, field.key), lines: valueLines(field, value)});
  }
  for (const [key, value] of Object.entries(stored)) {
    if (fields.some((field) => field.key === key || field.key.startsWith(`${key}.`))) continue;
    rows.push({key, label: key, lines: plainLines(value)});
  }
  return rows;
}
