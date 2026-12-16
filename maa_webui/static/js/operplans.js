// The 干员培养 plan list (`oper_plans`, DESIGN 6.5): stored plans <-> entries of the form, the goals an operator can
// have, the GUI's defaults and its rules between goals (OperProgressPlanItemViewModel, MaaWpfGui v6.23.4), and the
// rows of the operator search. Pure: no DOM, so tests/js/ can run it under node. `operators` is the `options` list of
// GET /api/options/operators, or null when there is no operator data.

import {L, lang, t} from "./i18n.js";
import {isObject} from "./paths.js";

// The classes as the GUI writes them into `role` (its OperatorRole names). MaaCore reads `role` as its battle::Role by
// name in any ASCII case, so "warrior" and "WARRIOR" work too; "Unknown", like no role, has it look the name up, and
// "Drone" is refused.
export const ROLES = ["Pioneer", "Warrior", "Tank", "Sniper", "Caster", "Medic", "Support", "Special"];
const CORE_ROLES = new Map(["Unknown", ...ROLES, "Drone"].map((role) => [role.toLowerCase(), role]));
const KEYS = new Set(["role", "name", "elite", "skill_level", "skill_mastery"]);
// The goals of one entry, each a select: 0 is `---` (not set).
export const GOALS = ["elite", "skill_level", "m1", "m2", "m3"];

const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
const range = (from, to) => Array.from({length: Math.max(0, to - from + 1)}, (_, index) => from + index);
const asciiLower = (text) => text.replace(/[A-Z]/g, (letter) => letter.toLowerCase());

// The class a stored `role` names, as MaaCore reads it ("Unknown" and "Drone" included); null for anything it refuses.
export function roleOf(value) {
  return typeof value === "string" ? CORE_ROLES.get(asciiLower(value)) || null : null;
}

// What an operator can have, by rarity. Skills: the GUI's SkillCount (6★ three, 5★ and 4★ two, 3★ one, fewer stars
// none). Elite: 4★ to 6★ up to 2, 3★ up to 1, fewer stars none (the game's promotion caps). Skill level 2 to 7 needs a
// skill. Mastery needs Elite 2 (MaaCore's execute_mastery), so only 4★ to 6★ get it, for each of their skills. Without
// the operator (no data) MaaCore's own ranges: Elite 2, three skills.
export function limitsOf(op) {
  if (!op) return {elite: 2, skills: 3, mastery: 3};
  const rarity = op.rarity;
  const skills = rarity >= 6 ? 3 : rarity >= 4 ? 2 : rarity === 3 ? 1 : 0;
  const elite = rarity >= 4 ? 2 : rarity === 3 ? 1 : 0;
  return {elite, skills, mastery: elite >= 2 ? skills : 0};
}

// The goals of a stored plan in MaaCore's ranges (OperProgressTask::check_json), 0 for one not set; null when a
// value is outside them or not an integer (null included: MaaCore refuses it like a wrong type).
function readGoals(plan) {
  const goal = (key, low, high) => (!own(plan, key) ? 0 : Number.isInteger(plan[key]) && plan[key] >= low && plan[key] <= high ? plan[key] : null);
  const elite = goal("elite", 1, 2);
  const level = goal("skill_level", 2, 7);
  let mastery = [0, 0, 0];
  if (own(plan, "skill_mastery")) {
    const stored = plan.skill_mastery;
    mastery = Array.isArray(stored) && stored.length === 3 && stored.every((item) => Number.isInteger(item) && item >= 0 && item <= 3) ? stored.slice() : null;
  }
  if (elite === null || level === null || mastery === null) return null;
  return {elite, skill_level: level, mastery};
}

const kept = (plan, note, vars = {}) => ({plan, note, vars, op: null, goals: null, limits: null});

// One stored plan -> an entry. An entry the form can show has `note` null, its operator (null without data), its goals
// and the operator's limits. Anything else is kept as it is, with the reason in `note`: not an object, a key MaaCore
// does not take, no name, a class MaaCore refuses, a goal outside MaaCore's ranges, an operator that is not in the list
// (with data), or a name of several classes without a class.
export function readPlan(plan, operators) {
  if (!isObject(plan)) return kept(plan, "not_object");
  const extra = Object.keys(plan).find((key) => !KEYS.has(key));
  if (extra !== undefined) return kept(plan, "unknown_key", {key: extra});
  if (typeof plan.name !== "string" || !plan.name.trim()) return kept(plan, "bad_name");
  const role = own(plan, "role") ? roleOf(plan.role) : "Unknown";
  if (!role || role === "Drone") return kept(plan, "bad_role");
  const goals = readGoals(plan);
  if (!goals) return kept(plan, "bad_value");
  let op = null;
  if (operators) {
    const named = operators.filter((item) => item.name === plan.name && (role === "Unknown" || item.role === role));
    if (!named.length) return kept(plan, "not_listed");
    if (new Set(named.map((item) => item.role)).size > 1) return kept(plan, "needs_role");
    op = named[0];
  }
  return {plan, note: null, vars: {}, op, goals, limits: limitsOf(op)};
}

// The stored value -> {list, entries}; `list` is false for a value that is not a list, which the form keeps as it is.
export function planEntries(value, operators) {
  if (!Array.isArray(value)) return {list: false, entries: []};
  return {list: true, entries: value.map((plan) => readPlan(plan, operators))};
}

// A plan as the GUI sends it: `role` (as stored; a plan without one stays without) and `name`, then only the goals
// that are set; `skill_mastery` only when one of its levels is above 0.
function buildPlan(original, goals) {
  const plan = {};
  if (own(original, "role")) plan.role = original.role;
  plan.name = original.name;
  if (goals.elite) plan.elite = goals.elite;
  if (goals.skill_level) plan.skill_level = goals.skill_level;
  if (goals.mastery.some((level) => level > 0)) plan.skill_mastery = goals.mastery.slice();
  return plan;
}

// A new plan with the GUI's defaults (Elite 2, skill level 7, mastery 3 on every skill), within what the operator can have.
export function newPlan(op) {
  const limits = limitsOf(op);
  return buildPlan({role: op.role, name: op.name}, {elite: limits.elite, skill_level: limits.skills ? 7 : 0, mastery: [0, 1, 2].map((index) => (index < limits.mastery ? 3 : 0))});
}

export function goalValue(entry, goal) {
  if (goal === "elite" || goal === "skill_level") return entry.goals[goal];
  return entry.goals.mastery[Number(goal.slice(1)) - 1];
}

// The plan with one goal changed, and the GUI's rules between goals: a skill level below 7 clears the mastery goals
// (mastery needs level 7), a mastery goal raises a skill level goal that is set to 7.
export function setGoal(entry, goal, value) {
  const goals = {elite: entry.goals.elite, skill_level: entry.goals.skill_level, mastery: entry.goals.mastery.slice()};
  if (goal === "elite") {
    goals.elite = value;
  } else if (goal === "skill_level") {
    goals.skill_level = value;
    if (value > 0 && value < 7) goals.mastery = [0, 0, 0];
  } else {
    goals.mastery[Number(goal.slice(1)) - 1] = value;
    if (value > 0 && goals.skill_level) goals.skill_level = 7;
  }
  return buildPlan(entry.plan, goals);
}

// A goal's choices: 0 (`---`) and what the operator can have; `extra` is a stored value outside that, which the
// select shows as the current value until it is changed.
export function goalChoices(entry, goal) {
  const {elite, skills, mastery} = entry.limits;
  const offered = goal === "elite" ? range(1, elite) : goal === "skill_level" ? (skills ? range(2, 7) : []) : Number(goal.slice(1)) <= mastery ? range(1, 3) : [];
  const current = goalValue(entry, goal);
  return {values: [0, ...offered], extra: current && !offered.includes(current) ? current : null};
}

export function goalText(goal, value) {
  if (!value) return t("oper.not_set");
  if (goal === "elite") return String(value);
  if (goal === "skill_level") return `Lv. ${value}`;
  return t("oper.mastery", {level: value});
}

export function roleLabel(role) {
  return t(`oper.role.${role}`);
}

// An operator's name in the page's language; a name that more than one operator has carries the class, as in the GUI:
// `-近卫` in the search list, `(近卫)` in the plan list.
export function operatorName(op, inList = false) {
  const name = L({zh: op.name, en: op.name_en}, op.name);
  if (!op.shared) return name;
  return inList ? `${name}(${roleLabel(op.role)})` : `${name}-${roleLabel(op.role)}`;
}

// The name an entry shows: the operator's, else the stored name with its class when MaaCore reads one.
export function entryName(entry) {
  if (entry.op) return operatorName(entry.op, true);
  const plan = entry.plan;
  if (!isObject(plan) || typeof plan.name !== "string" || !plan.name.trim()) return "?";
  const role = roleOf(plan.role);
  return ROLES.includes(role) ? `${plan.name}(${roleLabel(role)})` : plan.name;
}

// Rows of the operator search, in the GUI's order: rarity from high to low, then the name in the page's language
// (that language's collation, as the GUI's CurrentCultureIgnoreCase). Found by the Chinese and the English name.
export function operatorRows(operators, language = lang()) {
  const collator = new Intl.Collator(language === "en" ? "en" : "zh-CN", {sensitivity: "base"});
  const named = (operators || []).map((op) => ({op, name: L({zh: op.name, en: op.name_en}, op.name)}));
  named.sort((a, b) => b.op.rarity - a.op.rarity || collator.compare(a.name, b.name));
  return named.map(({op}) => ({value: operatorName(op), text: "", end: roleLabel(op.role), keys: [op.name, op.name_en], op}));
}

// The operator a typed text names: one row's shown name (any case), else the one operator with that Chinese or English
// name. Null when there is none or more than one, so that only an operator of the list can be added.
export function findOperator(rows, text) {
  const needle = String(text || "").trim().toLowerCase();
  if (!needle) return null;
  const shown = rows.filter((row) => row.value.toLowerCase() === needle);
  if (shown.length === 1) return shown[0].op;
  const named = rows.filter((row) => row.keys.some((key) => key.toLowerCase() === needle));
  return named.length === 1 ? named[0].op : null;
}
