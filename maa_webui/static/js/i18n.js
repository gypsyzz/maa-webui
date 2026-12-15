// UI strings (catalog/i18n/*.json) and schema labels ({zh, en}). Elements built with data-i18n* attributes are
// relabelled in place when the language changes; views listen for the change to rebuild schema-driven parts.

const tables = {zh: {}, en: {}};
let current = "zh";
const listeners = new Set();

export function initI18n(strings, lang) {
  tables.zh = (strings && strings.zh) || {};
  tables.en = (strings && strings.en) || {};
  current = lang === "en" ? "en" : "zh";
}

export function lang() {
  return current;
}

function other() {
  return current === "zh" ? "en" : "zh";
}

function fill(text, vars) {
  if (!vars) return text;
  return text.replace(/\{(\w+)\}/g, (match, name) => (Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match));
}

// A UI string: current language, then the other language, then the key itself.
export function t(key, vars) {
  const text = tables[current][key] ?? tables[other()][key] ?? key;
  return fill(text, vars);
}

// A schema label {zh, en}: current language, then the other one, then `fallback` (usually the key).
export function L(value, fallback = "") {
  if (value === null || value === undefined) return fallback;
  if (typeof value === "string") return value;
  return value[current] || value[other()] || fallback;
}

// A time for display: local date and time to the minute, from an ISO string.
export function formatTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  const pad = (number) => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

// Short weekday name in the current language; 1 is Monday, 7 is Sunday (1 January 2024 was a Monday).
export function weekdayName(day) {
  return new Intl.DateTimeFormat(current === "zh" ? "zh-CN" : "en", {weekday: "short", timeZone: "UTC"}).format(new Date(Date.UTC(2024, 0, day)));
}

export function setLang(next) {
  next = next === "en" ? "en" : "zh";
  if (next === current) return;
  current = next;
  document.documentElement.lang = current === "zh" ? "zh-CN" : "en";
  applyI18n(document);
  for (const listener of listeners) listener(current);
}

export function onLangChange(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function vars(el) {
  if (!el.dataset.i18nVars) return undefined;
  try {
    return JSON.parse(el.dataset.i18nVars);
  } catch {
    return undefined;
  }
}

// Set an element's text from a key (with optional {name} variables) so a language change relabels it.
export function bindText(el, key, values) {
  el.dataset.i18n = key;
  if (values) el.dataset.i18nVars = JSON.stringify(values);
  else delete el.dataset.i18nVars;
  el.textContent = t(key, values);
  return el;
}

export function applyI18n(root) {
  for (const el of root.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n, vars(el));
  for (const el of root.querySelectorAll("[data-i18n-title]")) el.title = t(el.dataset.i18nTitle);
  for (const el of root.querySelectorAll("[data-i18n-label]")) el.setAttribute("aria-label", t(el.dataset.i18nLabel));
  for (const el of root.querySelectorAll("[data-i18n-placeholder]")) el.placeholder = t(el.dataset.i18nPlaceholder);
}
