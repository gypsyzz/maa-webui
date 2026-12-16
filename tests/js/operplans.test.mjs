// The 干员培养 plan list (static/js/operplans.js, DESIGN 6.5): stored plans -> entries -> plans, the goals per rarity,
// the GUI's defaults and rules, kept entries, and the operator search. `OPERATORS` is shaped like
// GET /api/options/operators; two of them share a name, as operators of different classes may.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {initI18n} from "../../maa_webui/static/js/i18n.js";
import {GOALS, entryName, findOperator, goalChoices, goalText, limitsOf, newPlan, operatorRows, planEntries, readPlan, roleOf, setGoal} from "../../maa_webui/static/js/operplans.js";
import {matchRows} from "../../maa_webui/static/js/suggest.js";

const I18N = new URL("../../maa_webui/catalog/i18n/", import.meta.url);
const strings = {zh: JSON.parse(readFileSync(new URL("zh.json", I18N), "utf8")), en: JSON.parse(readFileSync(new URL("en.json", I18N), "utf8"))};

const op = (name, name_en, role, rarity, extra = {}) => ({name, name_en, role, rarity, ...extra});
const OPERATORS = [
  op("能天使", "Exusiai", "Sniper", 6),
  op("银灰", "SilverAsh", "Warrior", 6),
  op("艾雅法拉", "Eyjafjalla", "Caster", 6),
  op("德克萨斯", "Texas", "Pioneer", 5),
  op("双子", "Twins", "Warrior", 5, {shared: true}),
  op("双子", "Twins", "Medic", 5, {shared: true}),
  op("杜宾", "Dobermann", "Warrior", 4),
  op("芬", "Fang", "Pioneer", 3),
  op("夜刀", "Yato", "Pioneer", 2),
  op("Lancet-2", "Lancet-2", "Medic", 1),
];
const byName = (name) => OPERATORS.find((item) => item.name === name);

test("role: MaaCore's class names in any ASCII case, nothing else", () => {
  for (const spelling of ["Warrior", "warrior", "WARRIOR", "wArRiOr"]) assert.equal(roleOf(spelling), "Warrior", spelling);
  assert.equal(roleOf("unknown"), "Unknown");
  assert.equal(roleOf("DRONE"), "Drone");
  // get_role_type's other names are not how MaaCore reads this param; nor are numbers.
  for (const other of ["Guard", "近卫", "Vanguard", "", 2, null, undefined, ["Warrior"]]) assert.equal(roleOf(other), null, String(other));
});

test("limits per rarity: skills as the GUI's SkillCount, Elite caps, mastery only with Elite 2", () => {
  const limits = (rarity) => limitsOf({rarity});
  assert.deepEqual(limits(6), {elite: 2, skills: 3, mastery: 3});
  assert.deepEqual(limits(5), {elite: 2, skills: 2, mastery: 2});
  assert.deepEqual(limits(4), {elite: 2, skills: 2, mastery: 2});
  assert.deepEqual(limits(3), {elite: 1, skills: 1, mastery: 0});
  assert.deepEqual(limits(2), {elite: 0, skills: 0, mastery: 0});
  assert.deepEqual(limits(1), {elite: 0, skills: 0, mastery: 0});
  // No operator data: MaaCore's own ranges.
  assert.deepEqual(limitsOf(null), {elite: 2, skills: 3, mastery: 3});
});

test("choices per rarity: --- plus what the operator can have", () => {
  const choices = (name) => {
    const entry = readPlan({role: byName(name).role, name}, OPERATORS);
    return Object.fromEntries(GOALS.map((goal) => [goal, goalChoices(entry, goal).values]));
  };
  const levels = [0, 2, 3, 4, 5, 6, 7];
  assert.deepEqual(choices("能天使"), {elite: [0, 1, 2], skill_level: levels, m1: [0, 1, 2, 3], m2: [0, 1, 2, 3], m3: [0, 1, 2, 3]});
  assert.deepEqual(choices("德克萨斯"), {elite: [0, 1, 2], skill_level: levels, m1: [0, 1, 2, 3], m2: [0, 1, 2, 3], m3: [0]});
  assert.deepEqual(choices("杜宾"), {elite: [0, 1, 2], skill_level: levels, m1: [0, 1, 2, 3], m2: [0, 1, 2, 3], m3: [0]});
  assert.deepEqual(choices("芬"), {elite: [0, 1], skill_level: levels, m1: [0], m2: [0], m3: [0]});
  assert.deepEqual(choices("夜刀"), {elite: [0], skill_level: [0], m1: [0], m2: [0], m3: [0]});
  assert.deepEqual(choices("Lancet-2"), {elite: [0], skill_level: [0], m1: [0], m2: [0], m3: [0]});
  // A stored goal MaaCore takes but the operator cannot reach stays shown as the current value until changed.
  const fang = readPlan({role: "Pioneer", name: "芬", elite: 2, skill_mastery: [1, 0, 0]}, OPERATORS);
  assert.equal(fang.note, null);
  assert.deepEqual(goalChoices(fang, "elite"), {values: [0, 1], extra: 2});
  assert.deepEqual(goalChoices(fang, "m1"), {values: [0], extra: 1});
  assert.deepEqual(goalChoices(fang, "m2"), {values: [0], extra: null});
  const texas = readPlan({role: "Pioneer", name: "德克萨斯", skill_mastery: [0, 0, 3]}, OPERATORS);
  assert.deepEqual(goalChoices(texas, "m3"), {values: [0], extra: 3});
});

test("defaults of a new entry: the GUI's (Elite 2, level 7, mastery 3) within the operator's limits", () => {
  assert.deepEqual(newPlan(byName("能天使")), {role: "Sniper", name: "能天使", elite: 2, skill_level: 7, skill_mastery: [3, 3, 3]});
  assert.deepEqual(newPlan(byName("德克萨斯")), {role: "Pioneer", name: "德克萨斯", elite: 2, skill_level: 7, skill_mastery: [3, 3, 0]});
  assert.deepEqual(newPlan(byName("杜宾")), {role: "Warrior", name: "杜宾", elite: 2, skill_level: 7, skill_mastery: [3, 3, 0]});
  assert.deepEqual(newPlan(byName("芬")), {role: "Pioneer", name: "芬", elite: 1, skill_level: 7});
  assert.deepEqual(newPlan(byName("夜刀")), {role: "Pioneer", name: "夜刀"});
  assert.deepEqual(newPlan(OPERATORS[5]), {role: "Medic", name: "双子", elite: 2, skill_level: 7, skill_mastery: [3, 3, 0]});
});

test("every combination of set and unset goals: read as stored, saved back equal, rebuilt in the GUI's shape", () => {
  const elites = [undefined, 1, 2];
  const levels = [undefined, 2, 5, 7];
  const masteries = [undefined, [3, 0, 0], [0, 2, 3], [1, 1, 1], [0, 0, 0]];
  const roles = [undefined, "Sniper", "sniper", "SNIPER", "Unknown"];
  for (const operators of [OPERATORS, null]) {
    for (const role of roles) {
      for (const elite of elites) {
        for (const level of levels) {
          for (const mastery of masteries) {
            const plan = {};
            if (role !== undefined) plan.role = role;
            plan.name = "能天使";
            if (elite !== undefined) plan.elite = elite;
            if (level !== undefined) plan.skill_level = level;
            if (mastery !== undefined) plan.skill_mastery = mastery;
            const where = JSON.stringify(plan);
            const value = [plan];
            const {list, entries} = planEntries(value, operators);
            assert.equal(list, true);
            const [entry] = entries;
            assert.equal(entry.note, null, where);
            assert.equal(entry.op, operators ? OPERATORS[0] : null, where);
            assert.deepEqual(entry.goals, {elite: elite || 0, skill_level: level || 0, mastery: mastery || [0, 0, 0]}, where);
            // Nothing edited: the very objects that were stored.
            assert.equal(entries.map((item) => item.plan)[0], plan, where);
            // Choosing the value a goal already has rebuilds the plan in the GUI's shape: the stored role spelling (or
            // none), `name`, then only the goals that are set; an all-zero mastery is left out.
            const shaped = {...(role !== undefined ? {role} : {}), name: "能天使"};
            if (elite) shaped.elite = elite;
            if (level) shaped.skill_level = level;
            if (mastery && mastery.some(Boolean)) shaped.skill_mastery = mastery;
            assert.deepEqual(setGoal(entry, "elite", entry.goals.elite), shaped, where);
            assert.deepEqual(Object.keys(setGoal(entry, "elite", entry.goals.elite)), Object.keys(shaped), where);
            // Unsetting everything leaves role and name.
            let cleared = entry;
            for (const goal of ["m1", "m2", "m3", "skill_level", "elite"]) cleared = readPlan(setGoal(cleared, goal, 0), operators);
            assert.deepEqual(cleared.plan, {...(role !== undefined ? {role} : {}), name: "能天使"}, where);
          }
        }
      }
    }
  }
});

test("the GUI's rules: a level below 7 clears mastery, a mastery raises a set level to 7", () => {
  const entry = readPlan({role: "Sniper", name: "能天使", elite: 2, skill_level: 7, skill_mastery: [3, 2, 0]}, OPERATORS);
  assert.deepEqual(setGoal(entry, "skill_level", 6), {role: "Sniper", name: "能天使", elite: 2, skill_level: 6});
  assert.deepEqual(setGoal(entry, "skill_level", 0), {role: "Sniper", name: "能天使", elite: 2, skill_mastery: [3, 2, 0]});
  const low = readPlan({role: "Sniper", name: "能天使", skill_level: 4}, OPERATORS);
  assert.deepEqual(setGoal(low, "m3", 1), {role: "Sniper", name: "能天使", skill_level: 7, skill_mastery: [0, 0, 1]});
  // Without a level goal a mastery goal does not add one.
  const none = readPlan({role: "Sniper", name: "能天使"}, OPERATORS);
  assert.deepEqual(setGoal(none, "m2", 3), {role: "Sniper", name: "能天使", skill_mastery: [0, 3, 0]});
  assert.deepEqual(setGoal(none, "elite", 1), {role: "Sniper", name: "能天使", elite: 1});
});

test("kept entries: whatever the form cannot show stays as it is, with the reason", () => {
  const cases = [
    ["not_object", "能天使"],
    ["not_object", null],
    ["not_object", [{name: "能天使"}]],
    ["not_object", 3],
    ["unknown_key", {role: "Sniper", name: "能天使", note: "x"}, {key: "note"}],
    ["bad_name", {role: "Sniper"}],
    ["bad_name", {role: "Sniper", name: "  "}],
    ["bad_name", {role: "Sniper", name: 7}],
    ["bad_role", {role: "近卫", name: "银灰"}],
    ["bad_role", {role: "Guard", name: "银灰"}],
    ["bad_role", {role: 2, name: "银灰"}],
    ["bad_role", {role: null, name: "银灰"}],
    ["bad_role", {role: "Drone", name: "银灰"}],
    ["bad_value", {role: "Warrior", name: "银灰", elite: 3}],
    ["bad_value", {role: "Warrior", name: "银灰", elite: 0}],
    ["bad_value", {role: "Warrior", name: "银灰", elite: "2"}],
    ["bad_value", {role: "Warrior", name: "银灰", elite: null}],
    ["bad_value", {role: "Warrior", name: "银灰", elite: 1.5}],
    ["bad_value", {role: "Warrior", name: "银灰", elite: true}],
    ["bad_value", {role: "Warrior", name: "银灰", skill_level: 1}],
    ["bad_value", {role: "Warrior", name: "银灰", skill_level: 8}],
    ["bad_value", {role: "Warrior", name: "银灰", skill_mastery: [3, 0]}],
    ["bad_value", {role: "Warrior", name: "银灰", skill_mastery: [4, 0, 0]}],
    ["bad_value", {role: "Warrior", name: "银灰", skill_mastery: [1, 2, 3, 0]}],
    ["bad_value", {role: "Warrior", name: "银灰", skill_mastery: null}],
    ["bad_value", {role: "Warrior", name: "银灰", skill_mastery: "300"}],
    ["not_listed", {role: "Warrior", name: "没有这个人"}],
    ["not_listed", {role: "Caster", name: "银灰"}],
    ["not_listed", {role: "Caster", name: "阿米娅"}],
    ["needs_role", {name: "双子", elite: 2}],
    ["needs_role", {role: "unknown", name: "双子"}],
  ];
  const value = cases.map(([, plan]) => plan);
  const {list, entries} = planEntries(value, OPERATORS);
  assert.equal(list, true);
  entries.forEach((entry, index) => {
    const [note, plan, vars = {}] = cases[index];
    assert.equal(entry.note, note, JSON.stringify(plan));
    assert.deepEqual(entry.vars, vars);
    assert.equal(entry.plan, plan);
  });
  // Saved back unchanged, also when moved: the plans are the stored values.
  assert.deepEqual(entries.map((entry) => entry.plan), value);
  // The class picks one of a shared name; an unknown operator without data is shown (it cannot be checked).
  assert.equal(readPlan({role: "Medic", name: "双子"}, OPERATORS).op, OPERATORS[5]);
  assert.equal(readPlan({role: "Warrior", name: "没有这个人", elite: 1}, null).note, null);
  assert.equal(readPlan({role: "Warrior", name: "没有这个人", elite: 3}, null).note, "bad_value");
  // A stored value that is not a list is no list of entries.
  for (const other of [{}, "x", null, 3]) assert.deepEqual(planEntries(other, OPERATORS), {list: false, entries: []});
});

test("operator search: GUI order, names in the page's language, shared names with the class, found by both names", () => {
  initI18n(strings, "zh");
  const zh = operatorRows(OPERATORS, "zh");
  // Rarity from high to low, then the name by its pinyin.
  assert.deepEqual(zh.map((row) => row.value), ["艾雅法拉", "能天使", "银灰", "德克萨斯", "双子-近卫", "双子-医疗", "杜宾", "芬", "夜刀", "Lancet-2"]);
  assert.deepEqual(zh.slice(0, 3).map((row) => row.end), ["术师", "狙击", "近卫"]);
  assert.deepEqual(matchRows(zh, "exu").map((row) => row.value), ["能天使"]);
  assert.deepEqual(matchRows(zh, "银").map((row) => row.value), ["银灰"]);
  assert.deepEqual(matchRows(zh, "狙击").map((row) => row.value), []); // the class is not searched
  assert.equal(findOperator(zh, "Exusiai"), OPERATORS[0]);
  assert.equal(findOperator(zh, " 能天使 "), OPERATORS[0]);
  assert.equal(findOperator(zh, "双子-医疗"), OPERATORS[5]);
  assert.equal(findOperator(zh, "双子"), null); // two operators
  assert.equal(findOperator(zh, "能天"), null);
  assert.equal(findOperator(zh, ""), null);
  assert.equal(entryName(readPlan({role: "Medic", name: "双子"}, OPERATORS)), "双子(医疗)");
  assert.equal(entryName(readPlan({role: "WARRIOR", name: "无数据"}, null)), "无数据(近卫)");
  assert.equal(entryName(readPlan("odd", OPERATORS)), "?");
  assert.equal(goalText("skill_level", 7), "Lv. 7");
  assert.equal(goalText("m1", 3), "专精 3");
  assert.equal(goalText("elite", 0), "---");

  initI18n(strings, "en");
  const en = operatorRows(OPERATORS, "en");
  assert.deepEqual(en.map((row) => row.value), ["Exusiai", "Eyjafjalla", "SilverAsh", "Texas", "Twins-Guard", "Twins-Medic", "Dobermann", "Fang", "Yato", "Lancet-2"]);
  assert.deepEqual(matchRows(en, "能天").map((row) => row.value), ["Exusiai"]);
  assert.deepEqual(matchRows(en, "TWIN").map((row) => row.value), ["Twins-Guard", "Twins-Medic"]);
  assert.equal(findOperator(en, "silverash"), OPERATORS[1]);
  assert.equal(entryName(readPlan({role: "Sniper", name: "能天使"}, OPERATORS)), "Exusiai");
  assert.equal(goalText("m2", 1), "Mastery 1");
  initI18n(strings, "zh");
});
