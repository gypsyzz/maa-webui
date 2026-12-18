// 抄作业 Copilot (DESIGN 7.3): the codes of prts.plus, the 作业 rows an entry keeps in its options (`jobs`), how the run
// sends them, and the words for a summary and for each error. Pure: no DOM, so tests/js/ can run it under node.

import {L, t} from "./i18n.js";
import {isObject} from "./paths.js";

export const MAX_ID = 2147483647;
export const MAX_JOBS = 50;
const CODE_RE = /^(?:(prts:\/\/s|s)|prts:\/\/|(maa:\/\/))?([0-9]{1,10})(s)?$/i;

// A code as the GUI reads it: prts://s<id> and s<id> a set (and maa://<id>s), prts://<id>, maa://<id> and <id> a 作业 (prefixes in any
// case). {kind: "job" | "set", id}, or null. Mirrors maa_webui/copilot.py parse_code.
export function parseCode(text) {
  const match = typeof text === "string" && text.length <= 200 ? CODE_RE.exec(text.trim()) : null;
  const id = match ? Number(match[3]) : 0;
  // maa://<id>s, the older code of a set, as maa-cli reads it; the suffix means nothing after another prefix.
  if (!match || !(id >= 1 && id <= MAX_ID) || (match[4] && !match[2])) return null;
  return {kind: match[1] || match[4] ? "set" : "job", id};
}

function validId(id) {
  return Number.isInteger(id) && id >= 1 && id <= MAX_ID;
}

// The rows stored in an entry's options; `bad` when a stored value is not such a list (the page then starts afresh).
export function jobRows(options) {
  const jobs = isObject(options) ? options.jobs : undefined;
  if (jobs === undefined || jobs === null) return {rows: [], bad: false};
  if (!Array.isArray(jobs) || jobs.length > MAX_JOBS || !jobs.every((row) => isObject(row) && validId(row.id) && (row.raid === undefined || typeof row.raid === "boolean"))) return {rows: [], bad: true};
  return {rows: jobs.map((row) => ({id: row.id, raid: row.raid === true})), bad: false};
}

// How a run sends the rows (copilot.py task_params): `single` as `filename`, `list` as a list, `none` without a 作业.
// 自动战斗 sends one 作业 with 突袭 as a list too: only MaaCore's list switches to 突袭.
export function sendMode(type, rows) {
  if (!rows.length) return "none";
  if (type === "Copilot") return rows.length === 1 && !rows[0].raid ? "single" : "list";
  if (type === "SSSCopilot") return "single";
  return rows.length === 1 ? "single" : "list";
}

// The rows after a load: 保全派驻 keeps one 作业, so a new one replaces it; the others append. `error` when the list
// would hold more than MAX_JOBS.
export function addRows(type, rows, loaded) {
  const fresh = loaded.map((row) => (type === "Copilot" ? {id: row.id, raid: row.raid === true} : {id: row.id}));
  if (type === "SSSCopilot") return {rows: fresh.slice(0, 1), error: null};
  if (rows.length + fresh.length > MAX_JOBS) return {rows, error: "too_many"};
  return {rows: [...rows, ...fresh], error: null};
}

// Rows as stored: 突袭 only on 自动战斗's.
export function storedRows(type, rows) {
  return rows.map((row) => (type === "Copilot" ? {id: row.id, raid: row.raid === true} : {id: row.id}));
}

// The stage of a summary: its code and name from the installed resource, else the 作业's own stage name.
export function stageText(summary) {
  if (!summary) return "";
  const stage = summary.stage || {};
  if (summary.kind === "ParadoxCopilot" && summary.operator) return L(summary.operator, stage.name || "");
  return stage.known ? [stage.code, stage.title].filter(Boolean).join(" ") : stage.name || "";
}

export function skillText(skill) {
  return Number.isInteger(skill) && skill > 0 ? t("copilot.skill_n", {n: skill}) : t("copilot.skill_default");
}

// An operator of a summary: `煌 (技能 2)`.
export function operText(oper) {
  return `${oper.name} (${skillText(oper.skill)})`;
}

const DIFFICULTY = {0: "copilot.normal", 1: "copilot.normal", 2: "copilot.raid", 3: "copilot.both"};

export function difficultyText(difficulty) {
  return t(DIFFICULTY[difficulty] || "copilot.normal");
}

// The words for a refused load or run: the server's `code` and `vars` in the page's language, else its message.
export function errorText(body, entries = {}) {
  const code = isObject(body) ? body.code : null;
  const vars = isObject(body) && isObject(body.vars) ? body.vars : {};
  const key = `copilot.err.${code}`;
  if (!code || t(key) === key) return isObject(body) && typeof body.error === "string" ? body.error : t("msg.network_error");
  const entry = vars.entry && entries[vars.entry] ? L(entries[vars.entry], vars.entry) : vars.entry || "";
  return t(vars.set && code === "not_found" ? "copilot.err.set_not_found" : key, {...vars, entry});
}

// The line after a load: the set's name and how many rows it gave, or the 作业's title.
export function loadedText(result, added) {
  const skipped = Array.isArray(result.skipped) ? result.skipped.length : 0;
  if (result.set) return t(skipped ? "copilot.loaded_set_skipped" : "copilot.loaded_set", {name: result.set.name || `s${result.set.id}`, count: added, skipped});
  const first = result.jobs && result.jobs[0] && result.items ? result.items[String(result.jobs[0].id)] : null;
  return t("copilot.loaded_job", {title: (first && first.title) || `#${first ? first.id : ""}`});
}
