// No raw JSON in any form (DESIGN 6.1, 6.6, 6.7): what the old JSON boxes stored shows in the new controls with the same
// meaning, and a value they cannot show is kept as it is (static/js/drops.js, operlist.js, readonly.js); the types that
// cannot be added any more show what they send as plain text.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {DROP_MAX, dropsValue, keptText, readDrops} from "../../maa_webui/static/js/drops.js";
import {initI18n} from "../../maa_webui/static/js/i18n.js";
import {canAdd, newItem, readItems, sameClass, setExtra, skillChoices} from "../../maa_webui/static/js/operlist.js";
import {plainInline, plainLines, readOnlyRows, valueLines} from "../../maa_webui/static/js/readonly.js";
import {enumIndex, parseFieldText} from "../../maa_webui/static/js/schema.js";
import {settingsTabs} from "../../maa_webui/static/js/weekdays.js";

const CATALOG = new URL("../../maa_webui/catalog/", import.meta.url);
const strings = {zh: JSON.parse(readFileSync(new URL("i18n/zh.json", CATALOG), "utf8")), en: JSON.parse(readFileSync(new URL("i18n/en.json", CATALOG), "utf8"))};
const loadTask = (name) => JSON.parse(readFileSync(new URL(`tasks/${name}.json`, CATALOG), "utf8"));
const ITEMS = [{value: "30012", label: {zh: "固源岩", en: "Orirock Cube"}}, {value: "31013", label: {zh: "凝胶", en: "Coagulating Gel"}}];
const OPERATORS = [
  {name: "能天使", name_en: "Exusiai", role: "Sniper", rarity: 6},
  {name: "德克萨斯", name_en: "Texas", role: "Pioneer", rarity: 5},
  {name: "芬", name_en: "Fang", role: "Pioneer", rarity: 3},
  {name: "夜刀", name_en: "Yato", role: "Pioneer", rarity: 2},
];

test("指定材料: one material and a count shows as such; every other stored shape is kept", () => {
  for (const none of [undefined, null, {}]) assert.deepEqual(readDrops(none, ITEMS), {state: "none"});
  assert.deepEqual(readDrops({30012: 10}, ITEMS), {state: "one", id: "30012", count: 10});
  assert.deepEqual(readDrops({30012: DROP_MAX}, ITEMS), {state: "one", id: "30012", count: DROP_MAX});
  for (const kept of [{30012: 10, 31013: 5}, {99999: 1}, {abc: "x"}, {30012: 0}, {30012: "10"}, {30012: 1.5}, {30012: DROP_MAX + 1}, [1, 2], "text", 5, true, false, ""]) assert.equal(readDrops(kept, ITEMS).state, "kept", JSON.stringify(kept));
  assert.equal(readDrops({30012: 10}, null).state, "kept", "without item data a stored choice is shown as it is");
  assert.deepEqual(dropsValue("30012", 7), {30012: 7});
  assert.equal(dropsValue("", 7), null, "nothing chosen: the key goes, nothing is sent");
  initI18n(strings, "zh");
  assert.equal(keptText({30012: 10, 31013: 5}, ITEMS), "固源岩 × 10, 凝胶 × 5");
  assert.equal(keptText({abc: "x"}, ITEMS), "abc × x");
  assert.equal(keptText([1, {b: null}], ITEMS), "1, (b: —)");
});

test("自动肉鸽's three values that may be unset: 默认, 是, 否, and any other stored value as the current one", () => {
  const fields = Object.fromEntries(loadTask("Roguelike").fields.map((field) => [field.key, field]));
  for (const key of ["use_foldartal", "check_collapsal_paradigms", "double_check_collapsal_paradigms"]) {
    const field = fields[key];
    assert.equal(enumIndex(field, null), 0, key);
    assert.equal(enumIndex(field, true), 1, key);
    assert.equal(enumIndex(field, false), 2, key);
    for (const other of ["true", 1, 0, {}, [], "default"]) assert.equal(enumIndex(field, other), -1, `${key} ${JSON.stringify(other)}`);
  }
});

test("operator rows: stored rows read as they were written, odd ones kept", () => {
  const support = readItems([{name: "能天使", use_support: true}, {name: "芬"}, {name: "不存在"}, {name: "能天使", skill: 1}, {use_support: true}, "银灰", {name: "x", use_support: "yes"}], "oper_support", OPERATORS);
  assert.equal(support.isList, true);
  assert.deepEqual(support.rows.map((row) => row.note), [null, null, null, "unknown_key", "bad_name", "not_object", "bad_setting"]);
  assert.equal(support.rows[0].op.name_en, "Exusiai");
  assert.equal(support.rows[2].unlisted, true);
  const skills = readItems([{name: "能天使", skill: 3, module: 1}, {name: "芬", skill: 3}, {name: "夜刀"}, {name: "德克萨斯", skill: 4}], "oper_skills", OPERATORS);
  assert.deepEqual(skills.rows.map((row) => row.note), [null, null, null, "bad_setting"]);
  // The skills an operator has, by rarity; a stored one beyond them stays as the current value.
  assert.deepEqual(skillChoices(skills.rows[0]), {values: [0, 1, 2, 3], extra: null});
  assert.deepEqual(skillChoices(skills.rows[1]), {values: [0, 1], extra: 3});
  assert.deepEqual(skillChoices(skills.rows[2]), {values: [0], extra: null});
  // A change touches the setting only; `module`, which the GUI writes, stays.
  assert.deepEqual(setExtra(skills.rows[0], "oper_skills", 2), {name: "能天使", skill: 2, module: 1});
  assert.deepEqual(newItem("oper_skills", OPERATORS[0]), {name: "能天使", skill: 0});
  assert.deepEqual(newItem("oper_support", OPERATORS[0]), {name: "能天使", use_support: false});
  for (const notList of [null, {name: "能天使"}, "能天使", 3]) assert.deepEqual(readItems(notList, "oper_support", OPERATORS), {isList: false, rows: []});
  assert.equal(canAdd("oper_support", [{}, {}]), true);
  assert.equal(canAdd("oper_support", [{}, {}, {}]), false, "MaaCore recruits three starting operators");
  assert.equal(canAdd("oper_skills", new Array(10).fill({})), true);
  assert.equal(canAdd("oper_skills", {}), false);
  assert.equal(sameClass(readItems([{name: "德克萨斯"}, {name: "芬"}], "oper_support", OPERATORS).rows), true);
  assert.equal(sameClass(readItems([{name: "德克萨斯"}, {name: "能天使"}], "oper_support", OPERATORS).rows), false);
});

test("no kind parses JSON any more", () => {
  for (const kind of ["json", "readonly", "drops"]) assert.deepEqual(parseFieldText({key: "x", kind, default: null}, '{"a": 1}'), {ok: true, value: '{"a": 1}'}, kind);
});

test("plain text, never JSON: lists one item per line, objects key: value", () => {
  assert.deepEqual(plainLines(["A", "B"]), ["A", "B"]);
  assert.deepEqual(plainLines({event_shop: {blacklist: ["家具", "招聘许可"]}}), ["event_shop: (blacklist: [家具, 招聘许可])"]);
  assert.deepEqual(plainLines("a\nb"), ["a", "b"]);
  assert.deepEqual(plainLines(null), []);
  assert.equal(plainInline([{filename: "/p/a.json", is_raid: true}]), "(filename: /p/a.json; is_raid: true)");
  assert.equal(plainLines(Array.from({length: 100}, (_, index) => index)).length, 61);
  // Minutes read as hours:minutes; a stored value that is no such number as it is.
  assert.deepEqual(valueLines({key: "t", kind: "duration"}, 460), ["7:40"]);
  assert.deepEqual(valueLines({key: "t", kind: "duration"}, "soon"), ["soon"]);
  assert.ok(plainLines("x".repeat(1000))[0].length <= 300);
});

test("a type that cannot be added shows what it sends, read-only, on one tab", () => {
  initI18n(strings, "zh");
  const custom = loadTask("Custom");
  assert.equal(custom.addable, false);
  assert.deepEqual(settingsTabs(custom), ["general"]);
  assert.deepEqual(settingsTabs(loadTask("Fight")), ["general", "advanced", "weekdays"]);
  assert.deepEqual(readOnlyRows(custom, {task_names: ["SS@Store@Begin", "Other"], params: {event_shop: {blacklist: ["家具"]}}}), [
    {key: "task_names", label: "任务名", lines: ["SS@Store@Begin", "Other"]},
    {key: "params", label: "任务附加参数", lines: ["event_shop: (blacklist: [家具])"]},
  ]);
  assert.deepEqual(readOnlyRows(custom, {task_names: ["A"], params: null}), [{key: "task_names", label: "任务名", lines: ["A"]}], "what is not sent is not shown");
  const copilot = loadTask("Copilot");
  const rows = readOnlyRows(copilot, {filename: "/p/a.json", loop_times: 2, formation: false, user_additional: [{name: "能天使", skill: 3}], copilot_list: [{filename: "/p/b.json", is_raid: true}], extra_key: 5});
  assert.deepEqual(
    rows.map((row) => [row.key, row.lines]),
    [
      ["filename", ["/p/a.json"]],
      ["loop_times", ["2"]],
      ["formation", ["否"]],
      ["copilot_list", ["(filename: /p/b.json; is_raid: true)"]],
      ["extra_key", ["5"]],
    ],
    "user_additional is hidden without 自动编队, as the renderer leaves it out",
  );
  const shown = readOnlyRows(copilot, {formation: true, user_additional: [{name: "能天使", skill: 3}, {name: "芬"}], formation_index: 2});
  assert.deepEqual(shown.find((row) => row.key === "user_additional").lines, ["能天使 · 技能 3", "芬"]);
  assert.deepEqual(shown.find((row) => row.key === "formation_index").lines, ["2"]);
  for (const name of ["Copilot", "SSSCopilot", "ParadoxCopilot", "Custom", "SingleStep", "VideoRecognition"]) assert.equal(loadTask(name).addable, false, name);
});
