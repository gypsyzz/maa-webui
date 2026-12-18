// 抄作业 Copilot (static/js/copilot.js, DESIGN 7.3): the codes of prts.plus as the GUI reads them (the same cases as
// tests/test_copilot.py), the rows an entry keeps, how a run sends them, and the words for a summary and each error.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {MAX_JOBS, addRows, difficultyText, errorText, jobRows, loadedText, operText, parseCode, sendMode, stageText, storedRows} from "../../maa_webui/static/js/copilot.js";
import {initI18n} from "../../maa_webui/static/js/i18n.js";

const I18N = new URL("../../maa_webui/catalog/i18n/", import.meta.url);
const strings = {zh: JSON.parse(readFileSync(new URL("zh.json", I18N), "utf8")), en: JSON.parse(readFileSync(new URL("en.json", I18N), "utf8"))};

test("codes: the forms the GUI accepts, nothing else", () => {
  const cases = [
    ["prts://40051", {kind: "job", id: 40051}],
    ["PRTS://40051", {kind: "job", id: 40051}],
    ["maa://40051", {kind: "job", id: 40051}],
    ["40051", {kind: "job", id: 40051}],
    ["  prts://40051 \n", {kind: "job", id: 40051}],
    ["prts://s23125", {kind: "set", id: 23125}],
    ["maa://23125s", {kind: "set", id: 23125}],
    ["prts://S23125", {kind: "set", id: 23125}],
    ["s23125", {kind: "set", id: 23125}],
    ["S23125", {kind: "set", id: 23125}],
    ["2147483647", {kind: "job", id: 2147483647}],
  ];
  for (const [text, expected] of cases) assert.deepEqual(parseCode(text), expected, text);
  for (const bad of ["", "prts://", "prts://s", "prts://x1", "prts://12345s", "s12345s", "12345s", "0", "prts://0", "2147483648", "../1", "1 2", "https://prts.plus/1", "prts://-5", "１２", null, 12, "1".repeat(201)]) assert.equal(parseCode(bad), null, String(bad));
});

test("rows: what an entry keeps, and a stored value that is no list of rows", () => {
  assert.deepEqual(jobRows({}), {rows: [], bad: false});
  assert.deepEqual(jobRows({jobs: [{id: 1}, {id: 2, raid: true}]}), {rows: [{id: 1, raid: false}, {id: 2, raid: true}], bad: false});
  for (const jobs of ["1", [{id: "1"}], [{id: 0}], [{id: 1, raid: 1}], [1], Array.from({length: MAX_JOBS + 1}, () => ({id: 1}))]) assert.deepEqual(jobRows({jobs}), {rows: [], bad: true}, JSON.stringify(jobs).slice(0, 40));
  assert.deepEqual(storedRows("Copilot", [{id: 1, raid: true}]), [{id: 1, raid: true}]);
  assert.deepEqual(storedRows("ParadoxCopilot", [{id: 1, raid: true}]), [{id: 1}]);
});

test("send mode: one 作业 as filename, a list as a list, 突袭 only through the list", () => {
  assert.equal(sendMode("Copilot", []), "none");
  assert.equal(sendMode("Copilot", [{id: 1, raid: false}]), "single");
  assert.equal(sendMode("Copilot", [{id: 1, raid: true}]), "list");
  assert.equal(sendMode("Copilot", [{id: 1}, {id: 2}]), "list");
  assert.equal(sendMode("SSSCopilot", [{id: 1}]), "single");
  assert.equal(sendMode("ParadoxCopilot", [{id: 1}]), "single");
  assert.equal(sendMode("ParadoxCopilot", [{id: 1}, {id: 2}]), "list");
});

test("adding: appended, 保全派驻 replaced, never more than the maximum", () => {
  assert.deepEqual(addRows("Copilot", [{id: 1, raid: false}], [{id: 2, raid: true}]), {rows: [{id: 1, raid: false}, {id: 2, raid: true}], error: null});
  assert.deepEqual(addRows("SSSCopilot", [{id: 1}], [{id: 2}]), {rows: [{id: 2}], error: null});
  assert.deepEqual(addRows("ParadoxCopilot", [], [{id: 3, raid: true}]), {rows: [{id: 3}], error: null});
  const full = Array.from({length: MAX_JOBS}, (_, index) => ({id: index + 1, raid: false}));
  assert.deepEqual(addRows("Copilot", full, [{id: 99}]), {rows: full, error: "too_many"});
});

test("summary words: the stage, the operators, the difficulty", () => {
  initI18n(strings, "zh");
  const summary = {id: 1, kind: "Copilot", stage: {name: "act35side_ex01", code: "AS-EX-1", title: "小偷与收款人", known: true}};
  assert.equal(stageText(summary), "AS-EX-1 小偷与收款人");
  assert.equal(stageText({...summary, stage: {name: "act99_x", code: "", title: "", known: false}}), "act99_x");
  assert.equal(stageText({kind: "ParadoxCopilot", stage: {name: "mem_absin_1", known: true, code: "mem_absin_1"}, operator: {zh: "苦艾", en: "Absinthe"}}), "苦艾");
  assert.equal(operText({name: "煌", skill: 2}), "煌 (技能 2)");
  assert.equal(operText({name: "煌", skill: null}), "煌 (默认技能)");
  assert.equal(difficultyText(3), "普通与突袭");
  initI18n(strings, "en");
  assert.equal(stageText({kind: "ParadoxCopilot", stage: {name: "mem_absin_1", known: true}, operator: {zh: "苦艾", en: "Absinthe"}}), "Absinthe");
  assert.equal(difficultyText(2), "Challenge");
});

test("errors in the page's words, the right entry named; an unknown code keeps the server's text", () => {
  initI18n(strings, "zh");
  const entries = {SSSCopilot: {zh: "保全派驻", en: "SSS"}};
  assert.equal(errorText({code: "wrong_kind", vars: {entry: "SSSCopilot", id: 5}, error: "x"}, entries), "这是「保全派驻」的作业，请在「保全派驻」中读取。");
  assert.equal(errorText({code: "not_found", vars: {id: 7, set: false}}), "prts.plus 上没有作业 7。");
  assert.equal(errorText({code: "not_found", vars: {id: 7, set: true}}), "prts.plus 上没有作业集 7，或其中的作业都已删除。");
  for (const code of ["bad_code", "network", "invalid", "mixed_set", "set_not_supported", "empty_set", "too_many", "not_configured"]) assert.ok(!errorText({code, vars: {id: 1, max: 50}}).includes("copilot.err"), code);
  assert.equal(errorText({code: "something_new", error: "the server says"}), "the server says");
  initI18n(strings, "en");
  assert.equal(errorText({code: "wrong_kind", vars: {entry: "SSSCopilot"}}, entries), "This job is for SSS; load it there.");
});

test("the line after a load", () => {
  initI18n(strings, "zh");
  assert.equal(loadedText({set: null, jobs: [{id: 1}], items: {1: {id: 1, title: "AS-EX-1 挂机"}}}, 1), "已读取：AS-EX-1 挂机");
  assert.equal(loadedText({set: {id: 3, name: "太阳"}, skipped: [], jobs: []}, 16), "作业集「太阳」：已加入 16 项。");
  assert.equal(loadedText({set: {id: 3, name: ""}, skipped: [9], jobs: []}, 2), "作业集「s3」：已加入 2 项；1 个作业在 prts.plus 上已不存在，已跳过。");
});
