// Field logic of the form renderer: show_if, omit, parsing, multi/ordered_multi values, the params <-> form round trip,
// and partial config merges. Uses the shipped catalog where it matters.
// Run with: node --test tests/js/

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {
  applyFormValues,
  askBefore,
  clipDuration,
  conditionTrue,
  configPatch,
  derivedValue,
  durationParts,
  enumIndex,
  fieldMap,
  fieldValue,
  fieldVisible,
  formatDuration,
  formatFieldText,
  formValues,
  isOmitted,
  mergeConfig,
  orderedRows,
  orderedValue,
  parseFieldText,
  readDuration,
  rollDuration,
  toggleMulti,
  writeDerived,
  writeField,
} from "../../maa_webui/static/js/schema.js";

const CATALOG = new URL("../../maa_webui/catalog/", import.meta.url);
const loadTask = (name) => JSON.parse(readFileSync(new URL(`tasks/${name}.json`, CATALOG), "utf8"));

const label = (text) => ({zh: text, en: text});

test("show_if: eq / ne / in / all / any, absent keys use the field default", () => {
  const fields = [
    {key: "mode", kind: "enum", label: label("m"), default: 0, options: [{value: 0, label: label("0")}, {value: 1, label: label("1")}]},
    {key: "theme", kind: "string", label: label("t"), default: "Phantom"},
    {key: "flag", kind: "bool", label: label("f"), default: false},
  ];
  const byKey = fieldMap(fields);
  assert.equal(conditionTrue({key: "mode", eq: 0}, {}, byKey), true);
  assert.equal(conditionTrue({key: "mode", eq: 1}, {}, byKey), false);
  assert.equal(conditionTrue({key: "mode", eq: 1}, {mode: 1}, byKey), true);
  assert.equal(conditionTrue({key: "theme", ne: "BlackFlow"}, {}, byKey), true);
  assert.equal(conditionTrue({key: "theme", ne: "BlackFlow"}, {theme: "BlackFlow"}, byKey), false);
  assert.equal(conditionTrue({key: "mode", in: [1, 2]}, {mode: 2}, byKey), true);
  assert.equal(conditionTrue({key: "mode", in: [1, 2]}, {}, byKey), false);
  assert.equal(conditionTrue({all: [{key: "mode", eq: 1}, {key: "theme", ne: "BlackFlow"}]}, {mode: 1}, byKey), true);
  assert.equal(conditionTrue({all: [{key: "mode", eq: 1}, {key: "theme", ne: "BlackFlow"}]}, {mode: 1, theme: "BlackFlow"}, byKey), false);
  assert.equal(conditionTrue({any: [{key: "mode", eq: 1}, {key: "flag", eq: true}]}, {flag: true}, byKey), true);
  assert.equal(conditionTrue({any: [{key: "mode", eq: 1}, {key: "flag", eq: true}]}, {}, byKey), false);
  // true is not 1.
  assert.equal(conditionTrue({key: "flag", eq: 1}, {flag: true}, byKey), false);
  // Unknown key compares as null.
  assert.equal(conditionTrue({key: "nope", eq: null}, {}, byKey), true);
  // Malformed conditions do not hide anything.
  assert.equal(conditionTrue(null, {}, byKey), true);
  assert.equal(conditionTrue({key: 3, eq: 1}, {}, byKey), true);
});

test("show_if on the shipped Roguelike schema: investment_with_more_score needs mode 1 and a theme other than BlackFlow", () => {
  const schema = loadTask("Roguelike");
  const byKey = fieldMap(schema.fields);
  const field = byKey.get("investment_with_more_score");
  assert.ok(field && field.show_if);
  const params = structuredClone(schema.defaults);
  params.mode = 0;
  assert.equal(fieldVisible(field, params, byKey), false);
  params.mode = 1;
  assert.equal(fieldVisible(field, params, byKey), params.theme !== "BlackFlow");
  params.theme = "BlackFlow";
  assert.equal(fieldVisible(field, params, byKey), false);
  // Every show_if in the catalog refers to fields of the same form and evaluates without throwing.
  for (const item of schema.fields) fieldVisible(item, schema.defaults, byKey);
});

test("omit: never keeps, empty drops '' [] null, default drops a value equal to the default", () => {
  const never = {key: "a", kind: "string", default: "", omit: "never"};
  const empty = {key: "b", kind: "list", default: ["x"], omit: "empty"};
  const byDefault = {key: "c.d", kind: "int", default: 3, omit: "default"};
  const implicit = {key: "e", kind: "string", default: ""};
  assert.equal(isOmitted(never, ""), false);
  assert.equal(isOmitted(implicit, ""), false);
  assert.equal(isOmitted(empty, []), true);
  assert.equal(isOmitted(empty, ""), true);
  assert.equal(isOmitted(empty, null), true);
  assert.equal(isOmitted(empty, ["x"]), false);
  assert.equal(isOmitted(byDefault, 3), true);
  assert.equal(isOmitted(byDefault, 4), false);
  assert.equal(isOmitted({key: "f", kind: "bool", default: false, omit: "default"}, 0), false);

  const params = {a: "1", b: ["y"], c: {d: 4, other: 1}, unknown: {deep: [1]}};
  writeField(params, never, "");
  writeField(params, empty, []);
  writeField(params, byDefault, 3);
  assert.deepEqual(params, {a: "", c: {other: 1}, unknown: {deep: [1]}});
  writeField(params, byDefault, 5);
  assert.deepEqual(params.c, {other: 1, d: 5});
});

test("Fight times on the shipped schema: 0 means no limit, so the form never stores it", () => {
  // To MaaCore `times: 0` is zero battles; no limit is `times` left out.
  const schema = loadTask("Fight");
  const times = schema.fields.find((f) => f.key === "times");
  assert.ok(!("times" in schema.defaults));
  assert.equal(fieldValue(times, {stage: "1-7"}), 0);
  assert.equal(formValues(schema.fields, schema.defaults).times, 0);
  const params = {stage: "1-7", times: 5};
  writeField(params, times, 0);
  assert.deepEqual(params, {stage: "1-7"});
  writeField(params, times, 3);
  assert.deepEqual(params, {stage: "1-7", times: 3});
});

test("writeField copies values, so later edits of the form value do not leak into params", () => {
  const field = {key: "list", kind: "list", default: []};
  const value = ["a"];
  const params = writeField({}, field, value);
  value.push("b");
  assert.deepEqual(params.list, ["a"]);
});

test("round trip: params -> form -> params keeps field values and unknown keys", () => {
  const schema = loadTask("Recruit");
  const params = {
    ...structuredClone(schema.defaults),
    recruitment_time: {3: 300, 4: 540, 5: 540, 6: 540, 7: 99},
    some_new_maacore_option: {nested: [1, 2, {x: true}]},
    times: 4,
  };
  const values = formValues(schema.fields, params);
  assert.equal(values["recruitment_time.3"], 300);
  // A field absent from params shows its default, also when show_if hides it.
  const penguinId = schema.fields.find((f) => f.key === "penguin_id");
  assert.equal(fieldVisible(penguinId, params, fieldMap(schema.fields)), false);
  assert.equal(values.penguin_id, penguinId.default);
  const back = applyFormValues(params, schema.fields, values);
  assert.deepEqual(back.some_new_maacore_option, params.some_new_maacore_option);
  assert.equal(back.recruitment_time[7], 99);
  assert.equal(back.recruitment_time[3], 300);
  for (const field of schema.fields) {
    const omitted = field.omit === "empty" || field.omit === "default";
    if (!omitted) assert.deepEqual(fieldValue(field, back), values[field.key], field.key);
  }
  // Applying again is stable, and the input object was not changed.
  assert.deepEqual(applyFormValues(back, schema.fields, formValues(schema.fields, back)), back);
  assert.equal(params.recruitment_time[3], 300);
  assert.ok("some_new_maacore_option" in params);
});

test("round trip over every shipped schema: defaults survive params -> form -> params", () => {
  const order = JSON.parse(readFileSync(new URL("tasks/_order.json", CATALOG), "utf8"));
  for (const name of order) {
    const schema = loadTask(name);
    const params = {...structuredClone(schema.defaults), __unknown__: {kept: true}};
    const back = applyFormValues(params, schema.fields, formValues(schema.fields, params));
    assert.deepEqual(back.__unknown__, {kept: true}, name);
    for (const field of schema.fields) {
      if (Object.prototype.hasOwnProperty.call(values(params, field), "v")) {
        const stored = values(params, field).v;
        if (!isOmitted(field, stored)) assert.deepEqual(fieldValue(field, back), stored, `${name}.${field.key}`);
      }
    }
  }
  function values(params, field) {
    const parts = field.key.split(".");
    let current = params;
    for (const part of parts) {
      if (current === null || typeof current !== "object" || !(part in current)) return {};
      current = current[part];
    }
    return {v: current};
  }
});

test("parseFieldText: int, float, list, int_list, with ranges; no kind parses JSON", () => {
  const int = {key: "n", kind: "int", default: 0, min: 0, max: 10};
  assert.deepEqual(parseFieldText(int, " 7 "), {ok: true, value: 7});
  assert.equal(parseFieldText(int, "7.5").ok, false);
  assert.equal(parseFieldText(int, "").ok, false);
  assert.equal(parseFieldText(int, "abc").ok, false);
  assert.deepEqual(parseFieldText(int, "11"), {ok: false, error: "form.err_max", vars: {max: 10}});
  assert.deepEqual(parseFieldText(int, "-1"), {ok: false, error: "form.err_min", vars: {min: 0}});
  assert.deepEqual(parseFieldText({key: "f", kind: "float", default: 0}, "0.25"), {ok: true, value: 0.25});
  assert.equal(parseFieldText({key: "f", kind: "float", default: 0}, "x").ok, false);
  assert.deepEqual(parseFieldText({key: "l", kind: "list", default: []}, " a \n\n b\r\nc "), {ok: true, value: ["a", "b", "c"]});
  assert.deepEqual(parseFieldText({key: "l", kind: "list", default: []}, ""), {ok: true, value: []});
  assert.deepEqual(parseFieldText({key: "i", kind: "int_list", default: []}, "3\n 4 \n"), {ok: true, value: [3, 4]});
  assert.deepEqual(parseFieldText({key: "i", kind: "int_list", default: []}, "3\nx"), {ok: false, error: "form.err_int_line", vars: {line: 2}});
  // The `json` kind is gone (DESIGN 6.1): a field that still names it is text, never parsed.
  assert.deepEqual(parseFieldText({key: "j", kind: "json", default: null}, '{"30011": 10}'), {ok: true, value: '{"30011": 10}'});
  assert.deepEqual(parseFieldText({key: "s", kind: "string", default: ""}, " keep spaces "), {ok: true, value: " keep spaces "});
});

test("duration: two boxes of hours and minutes, stored as minutes; arrows roll over as in the GUI, a typed time is clipped", () => {
  const field = {key: "recruitment_time.3", kind: "duration", default: 540, min: 60, max: 540, step: 10};
  // Between min and max: down to a multiple of step. Outside: an arrow rolls over to the other end (the GUI's rule), a typed time is clipped.
  for (const [minutes, rolled, clipped] of [[60, 60, 60], [540, 540, 540], [460, 460, 460], [465, 460, 460], [69, 60, 60], [539, 530, 530], [59, 540, 60], [50, 540, 60], [0, 540, 60], [-10, 540, 60], [541, 60, 540], [550, 60, 540], [600, 60, 540], [6000, 60, 540]]) {
    assert.deepEqual([rollDuration(field, minutes), clipDuration(field, minutes)], [rolled, clipped], String(minutes));
  }
  // What the arrows do: one hour or one step from the stored time, through the same rule.
  const arrow = (from, delta) => durationParts(rollDuration(field, from + delta)).join(":");
  assert.deepEqual([arrow(480, 60), arrow(540, 60), arrow(510, 60), arrow(60, -60), arrow(90, -60), arrow(120, -60)], ["9:00", "1:00", "1:00", "9:00", "9:00", "1:00"], "hours");
  assert.deepEqual([arrow(110, 10), arrow(530, 10), arrow(540, 10), arrow(120, -10), arrow(60, -10)], ["2:00", "9:00", "1:00", "1:50", "9:00"], "minutes carry into the hours");
  // Typing: every time the two boxes spell, clipped; minutes from 60 carry; null while a box is no number.
  for (const [hours, minutes, value] of [["9", "00", 540], ["09", "0", 540], [" 7 ", "40", 460], ["7", "45", 460], ["7", "4", 420], ["1", "60", 120], ["8", "75", 540], ["9", "30", 540], ["12", "00", 540], ["0", "30", 60], ["0", "0", 60]]) {
    assert.equal(readDuration(field, hours, minutes), value, `${hours}:${minutes}`);
  }
  for (const [hours, minutes] of [["", "00"], ["9", ""], ["", ""], ["x", "00"], ["9", "a0"], ["-1", "00"], ["1.5", "00"], ["9", "0.5"], ["12345", "00"], [null, undefined]]) {
    assert.equal(readDuration(field, hours, minutes), null, `${hours}:${minutes}`);
  }
  // A whole time in one box, with either colon, counts for both.
  for (const [hours, minutes, value] of [["7:40", "00", 460], ["7：40", "", 460], ["3 ： 50", "10", 230], ["9", "2:30", 150], ["12：30", "00", 540], ["0:20", "00", 60]]) {
    assert.equal(readDuration(field, hours, minutes), value, `${hours}|${minutes}`);
  }
  // Without limits: from 0, in whole minutes, nothing to roll over to at the top.
  const free = {key: "d", kind: "duration", default: 0};
  assert.deepEqual([rollDuration(free, 0), rollDuration(free, 6007), rollDuration(free, -5), clipDuration(free, -5), readDuration(free, "100", "07")], [0, 6007, 0, 0, 6007]);
  // Stored minutes as the texts of the boxes and as one text; a stored value that is no such number shows empty boxes.
  assert.deepEqual([0, 5, 60, 65, 540, 6007].map(durationParts), [["0", "00"], ["0", "05"], ["1", "00"], ["1", "05"], ["9", "00"], ["100", "07"]]);
  assert.deepEqual([null, undefined, "9h", -10, 1.5, true].map(durationParts), Array(6).fill(["", ""]));
  assert.deepEqual([0, 5, 60, 465, 540].map(formatDuration), ["0:00", "0:05", "1:00", "7:45", "9:00"]);
  assert.deepEqual([null, undefined, "", "9h", -10, 1.5, true].map(formatDuration), ["", "", "", "9h", "-10", "1.5", "true"]);
});

test("formatFieldText is the inverse of parseFieldText for well-formed values", () => {
  const cases = [
    [{key: "n", kind: "int", default: 0}, 42],
    [{key: "f", kind: "float", default: 0}, 0.3],
    [{key: "l", kind: "list", default: []}, ["招聘许可", "龙门币"]],
    [{key: "i", kind: "int_list", default: []}, [1, 2, 3]],
    [{key: "s", kind: "text", default: ""}, "line 1\nline 2"],
  ];
  for (const [field, value] of cases) {
    assert.deepEqual(parseFieldText(field, formatFieldText(field, value)), {ok: true, value}, field.kind);
  }
});

test("multi keeps option order and unknown values; enum values keep their type", () => {
  const field = {key: "select", kind: "multi", default: [], options: [3, 4, 5, 6].map((value) => ({value, label: label(String(value))}))};
  assert.deepEqual(toggleMulti(field, [6, 4], 3, true), [3, 4, 6]);
  assert.deepEqual(toggleMulti(field, [6, 4, 99], 4, false), [6, 99]);
  assert.deepEqual(toggleMulti(field, null, 5, true), [5]);

  const series = {key: "series", kind: "enum", default: 1, options: [{value: 0, label: label("AUTO")}, {value: "0", label: label("zero")}, {value: true, label: label("yes")}, {value: -1, label: label("-1")}]};
  assert.equal(enumIndex(series, 0), 0);
  assert.equal(enumIndex(series, "0"), 1);
  assert.equal(enumIndex(series, true), 2);
  assert.equal(enumIndex(series, 1), -1);
});

test("Recruit on the shipped schema: one row of 自动确认 boxes, 选择 derived from it (4★ and above, never 3★)", () => {
  const schema = loadTask("Recruit");
  const byKey = fieldMap(schema.fields);
  const confirm = byKey.get("confirm");
  const select = byKey.get("select");
  assert.equal(select.from, "confirm");
  assert.equal(confirm.from, undefined);
  for (const [chosen, expected] of [
    [[3, 4], [4]],
    [[3], []],
    [[], []],
    [[6, 3, 5], [5, 6]],
    [[3, 4, 5, 6], [4, 5, 6]],
    [[4, 4, 99], [4]],
    [null, []],
  ]) {
    assert.deepEqual(derivedValue(select, chosen), expected, JSON.stringify(chosen));
  }
  assert.deepEqual(derivedValue(select, confirm.default), select.default, "the defaults follow the rule");
  assert.deepEqual(derivedValue(select, schema.defaults.confirm), schema.defaults.select);
  // The form writes 自动确认 and keeps the stored 选择 in step, whatever it was; other keys stay.
  const params = {confirm: [3, 4], select: [3, 4, 6], times: 4};
  writeField(params, confirm, toggleMulti(confirm, params.confirm, 5, true));
  writeDerived(params, byKey, confirm);
  assert.deepEqual(params, {confirm: [3, 4, 5], select: [4, 5], times: 4});
  writeField(params, confirm, toggleMulti(confirm, params.confirm, 4, false));
  writeDerived(params, byKey, confirm);
  assert.deepEqual(params, {confirm: [3, 5], select: [5], times: 4});
  const times = byKey.get("times");
  writeDerived(params, byKey, times);
  assert.deepEqual(params.select, [5], "another field changes nothing");
});

test("an option's ask: only ticking that option asks, not unticking, not an option already chosen, not the others", () => {
  const confirm = fieldMap(loadTask("Recruit").fields).get("confirm");
  const ask = askBefore(confirm, [3, 4], 6, true);
  assert.deepEqual(ask, {zh: "出现「高级资深干员」(6★)时，MAA 会自动选择 Tag 并确认招募。", en: "When a Top Operator tag (6★) appears, MAA selects the tags and confirms the recruitment by itself."});
  assert.equal(askBefore(confirm, [3, 4, 6], 6, false), null, "unticking");
  assert.equal(askBefore(confirm, [3, 4, 6], 6, true), null, "a task that has it already");
  assert.equal(askBefore(confirm, [3, 4], 5, true), null, "the other boxes");
  assert.equal(askBefore(confirm, null, 6, true), ask);
  assert.equal(askBefore({key: "x", kind: "multi", options: [{value: 1, label: label("1")}]}, [], 1, true), null);
});

test("ordered_multi: stored order first, then the rest; unknown values kept", () => {
  const field = {key: "facility", kind: "ordered_multi", default: [], options: ["Mfg", "Trade", "Power"].map((value) => ({value, label: label(value)}))};
  const rows = orderedRows(field, ["Power", "Custom", "Mfg"]);
  assert.deepEqual(rows.map((row) => [row.value, row.checked]), [["Power", true], ["Custom", true], ["Mfg", true], ["Trade", false]]);
  assert.equal(rows[1].label, null);
  rows[3].checked = true;
  [rows[0], rows[3]] = [rows[3], rows[0]];
  assert.deepEqual(orderedValue(rows), ["Trade", "Custom", "Mfg", "Power"]);
});

test("mergeConfig: sections merge key by key, niuza.options per entry, lists replaced", () => {
  const base = {
    connection: {preset: "ADB", address: "a", adb_path: "adb", config: ""},
    timers: {force: false, items: [{enabled: false, time: "01:00"}, {enabled: false, time: "02:00"}]},
    niuza: {selected: "A", options: {A: {x: 1}, B: {y: 2}}},
    client_type: "Official",
  };
  const merged = mergeConfig(base, {
    connection: {address: "b"},
    timers: {items: [{enabled: true, time: "03:00"}]},
    niuza: {options: {A: {x: 9}, B: null}},
    client_type: "YoStarEN",
  });
  assert.deepEqual(merged.connection, {preset: "ADB", address: "b", adb_path: "adb", config: ""});
  assert.deepEqual(merged.timers, {force: false, items: [{enabled: true, time: "03:00"}]});
  assert.deepEqual(merged.niuza.options, {A: {x: 9}});
  assert.equal(merged.client_type, "YoStarEN");
  assert.equal(base.connection.address, "a");

  // A pending patch keeps null deletions so they can still be sent.
  const pending = mergeConfig({niuza: {options: {B: null}}}, {niuza: {options: {C: {}}}}, true);
  assert.deepEqual(pending, {niuza: {options: {B: null, C: {}}}});
  assert.deepEqual(configPatch("instance_options.touch_mode", "ADB"), {instance_options: {touch_mode: "ADB"}});
});
