// Stage suggestions and the note under the stage field (static/js/stages.js), on a response shaped like
// GET /api/options/stages for client type Official on Tuesday 2026-12-15: the DS event is open, DS-6 is missing from
// the resource, XY-8 belongs to an event that starts later.

import assert from "node:assert/strict";
import test from "node:test";

import {initI18n} from "../../maa_webui/static/js/i18n.js";
import {EVENT_CODE_RE, dropLine, dropParts, dropStock, stageDrops, stageNote, stockText, tableDrops, visibleStages} from "../../maa_webui/static/js/stages.js";
import {matchRows} from "../../maa_webui/static/js/suggest.js";

const label = (text) => ({zh: text, en: text});
const event = (value, extra = {}) => ({value, label: label(value), kind: "event", open: true, usable: true, reason: "", event: "星星不愿入睡", start: "2026-12-02T04:00:00Z", expire: "2026-12-15T19:59:59Z", minimum_required: "v6.21.1", ...extra});
const permanent = (value, days, open, extra = {}) => ({value, label: label(value), kind: "permanent", open, days, ...extra});

const doc = {
  options: [
    event("DS-8"),
    event("DS-7"),
    event("DS-6", {usable: false, reason: "not_in_resource"}),
    event("XY-8", {open: false, start: "2026-12-20T08:00:00Z", event: "Later"}),
    permanent("1-7", [], true),
    permanent("CE-6", [2, 4, 6, 7], true),
    permanent("AP-5", [1, 4, 6, 7], false),
    permanent("LS-6", [], true),
    permanent("PR-A-1", [1, 4, 5, 7], false),
    permanent("OF-1", [], true, {hidden: true}),
  ],
  game_day: "2026-12-15",
  weekday: 2,
  resource_collection: false,
  activity: true,
};

test("suggestions: hiding keeps open and usable entries, never hidden ones", () => {
  assert.deepEqual(
    visibleStages(doc, true).map((entry) => entry.value),
    ["DS-8", "DS-7", "1-7", "CE-6", "LS-6"],
  );
  assert.deepEqual(
    visibleStages(doc, false).map((entry) => entry.value),
    ["DS-8", "DS-7", "DS-6", "XY-8", "1-7", "CE-6", "AP-5", "LS-6", "PR-A-1"],
  );
  assert.deepEqual(visibleStages(null, true), []);
  assert.deepEqual(visibleStages({}, false), []);
});

test("note: a permanent stage closed today, with its open days; open ones get none", () => {
  assert.deepEqual(stageNote(doc, "AP-5"), {kind: "closed_today", days: [1, 4, 6, 7]});
  assert.deepEqual(stageNote(doc, "PR-A-1"), {kind: "closed_today", days: [1, 4, 5, 7]});
  assert.equal(stageNote(doc, "CE-6"), null);
  assert.equal(stageNote(doc, "1-7"), null);
  assert.equal(stageNote(doc, "OF-1"), null); // hidden, but known: no "event ended" note
  // Lower stages of a series follow the listed one: CE-5 is open with CE-6, AP-4 closed with AP-5.
  assert.equal(stageNote(doc, "CE-5"), null);
  assert.deepEqual(stageNote(doc, "AP-4"), {kind: "closed_today", days: [1, 4, 6, 7]});
});

test("note: event-like codes that are not stages of the open event", () => {
  assert.deepEqual(stageNote(doc, "AD-7"), {kind: "event_ended"});
  assert.deepEqual(stageNote(doc, "ds-5"), {kind: "event_ended"});
  assert.equal(stageNote(doc, "DS-7"), null);
  assert.deepEqual(stageNote(doc, "XY-8"), {kind: "not_started", start: "2026-12-20T08:00:00Z"});
  assert.deepEqual(stageNote(doc, "DS-6"), {kind: "unusable", reason: "not_in_resource", minimum: "v6.21.1"});
  // Without activity data the open event is unknown, so no "event ended" note.
  assert.equal(stageNote({...doc, options: doc.options.filter((entry) => entry.kind === "permanent"), activity: false}, "AD-7"), null);
});

test("note: empty values and other hand-typed stages get none", () => {
  for (const value of ["", "4-10", "H10-1-Hard", "SSReopen-XX", "Annihilation", "Chernobog@Annihilation", "12-17-HARD", "AD-100"]) {
    assert.equal(stageNote(doc, value), null, value);
  }
  assert.equal(stageNote(null, "AD-7"), null);
  assert.equal(stageNote(doc, undefined), null);
});

test("the event-code pattern is the GUI's", () => {
  for (const value of ["AD-7", "UR-5", "AD-10", "ce-6"]) assert.ok(EVENT_CODE_RE.test(value), value);
  for (const value of ["AD-100", "A-7", "ADX-7", "1-7", "PR-A-1", "OF-F3", "SSReopen-OS"]) assert.ok(!EVENT_CODE_RE.test(value), value);
});

// Drops and depot stock (DESIGN 6.4, 9.4): a response with `drops` on the entries, `main_drops` and `items`.
const name = (zh, en) => ({zh, en});
const withDrops = {
  options: [
    event("UR-8", {drops: [["30073"]]}),
    event("UR-7", {drops: [["31013"]]}),
    event("UR-4", {drops: [], drop_text: "搓玉效率0.69"}),
    event("UR-3", {drops: [], drop_text: ""}),
    permanent("1-7", [], true, {drops: [["30012"]]}),
    permanent("CE-6", [2, 4, 6, 7], true, {tip: name("CE-6: 龙门币", "CE-6: LMD"), drops: []}),
    permanent("CA-5", [2, 3, 5, 7], true, {tip: name("CA-5: 技能", "CA-5: Skill Summary"), drops: [["3301", "3302", "3303"]]}),
    permanent("PR-A-1", [1, 4, 5, 7], true, {tip: name("PR-A-1/2: 奶&盾芯片", "PR-A-1/2: Med&Def Chip"), drops: [["3261", "3231"], ["3262", "3232"], ["3263", "3233"]]}),
    permanent("PR-B-1", [1, 2, 5, 6], true, {tip: name("PR-B-1/2: 术&狙芯片", "PR-B-1/2: Cst&Sni Chip"), drops: [["3251", "3241"], ["3252", "3242"], ["3253", "3243"]]}),
  ],
  activity: true,
  main_drops: {"1-7": "30012", "4-10": "30063", "12-17": "31053"},
  items: {
    30073: {name: name("扭转醇", "Loxic Kohl"), count: 12},
    31013: {name: name("凝胶", "Coagulating Gel"), count: null},
    30012: {name: name("固源岩", "Orirock Cube"), count: 0},
    30063: {name: {zh: "全新装置"}, count: 1234},
    31053: {name: name("化合切削液", "Compound Cutting Fluid"), count: null},
    3301: {name: {}, count: 3},
    3302: {name: {}, count: 0},
    3303: {name: {}, count: 41},
    3261: {name: {}, count: 5},
    3231: {name: {}, count: null},
    3262: {name: {}, count: 2},
    3232: {name: {}, count: 7},
    3263: {name: {}, count: null},
    3233: {name: {}, count: 1},
    3251: {name: {}, count: null},
    3241: {name: {}, count: null},
  },
};
const strings = {zh: {"stages.inventory": "库存"}, en: {"stages.inventory": "Inv:"}};

test("drop line: one item as the GUI's event tip, in the page's language, no bracket without a count", () => {
  initI18n(strings, "zh");
  assert.equal(dropLine(withDrops, "UR-8"), "UR-8: 扭转醇 (库存 12)");
  assert.equal(dropLine(withDrops, "UR-7"), "UR-7: 凝胶");
  assert.equal(dropLine(withDrops, "1-7"), "1-7: 固源岩 (库存 0)");
  initI18n(strings, "en");
  assert.equal(dropLine(withDrops, "UR-8"), "UR-8: Loxic Kohl (Inv: 12)");
  assert.equal(dropLine(withDrops, "UR-7"), "UR-7: Coagulating Gel");
  // A name in one language only is shown in the other too; numbers are plain digits.
  assert.equal(dropLine(withDrops, "4-10"), "4-10: 全新装置 (Inv: 1234)");
  initI18n(strings, "zh");
});

test("drop line: the catalog's tip with the groups, -- for a count not known, no bracket when none is", () => {
  initI18n(strings, "zh");
  assert.equal(dropLine(withDrops, "PR-A-1"), "PR-A-1/2: 奶&盾芯片 (库存 5&-- / 2&7 / --&1)");
  assert.equal(dropLine(withDrops, "CA-5"), "CA-5: 技能 (库存 3&0&41)");
  assert.equal(dropLine(withDrops, "PR-B-1"), "PR-B-1/2: 术&狙芯片");
  initI18n(strings, "en");
  assert.equal(dropLine(withDrops, "PR-A-1"), "PR-A-1/2: Med&Def Chip (Inv: 5&-- / 2&7 / --&1)");
  initI18n(strings, "zh");
});

test("drop line without an item: the event's text or the stage's tip, no number", () => {
  initI18n(strings, "zh");
  assert.equal(dropLine(withDrops, "UR-4"), "UR-4: 搓玉效率0.69");
  assert.equal(dropLine(withDrops, "CE-6"), "CE-6: 龙门币");
  initI18n(strings, "en");
  assert.equal(dropLine(withDrops, "CE-6"), "CE-6: LMD");
});

test("drop line: none for 当前/上次, stages without a known drop item and unknown codes", () => {
  initI18n(strings, "zh");
  for (const value of ["", "UR-3", "Annihilation", "ZZ-9", "SSReopen-UR", "constructor", "__proto__", "toString"]) {
    assert.equal(dropLine(withDrops, value), null, value);
  }
  assert.equal(dropLine(null, "UR-8"), null);
  assert.equal(dropLine(doc, "DS-8"), null); // a response without drops
  assert.equal(dropLine({...withDrops, items: undefined}, "UR-8"), null); // no name, no line
  assert.equal(dropLine({...withDrops, items: {...withDrops.items, 30073: {name: {}, count: 12}}}, "UR-8"), null);
});

test("drop line: a code typed by hand gets the resource's main drop, -HARD as its normal stage", () => {
  initI18n(strings, "zh");
  assert.equal(dropLine(withDrops, "4-10"), "4-10: 全新装置 (库存 1234)");
  assert.equal(dropLine(withDrops, "12-17-HARD"), "12-17-HARD: 化合切削液");
  assert.equal(dropLine(withDrops, "12-17-hard"), "12-17-hard: 化合切削液");
  assert.deepEqual(stageDrops(withDrops, "4-10"), [[{id: "30063", name: {zh: "全新装置"}, count: 1234}]]);
  // A listed stage keeps its own drops, also when they are none.
  assert.deepEqual(stageDrops({...withDrops, main_drops: {...withDrops.main_drops, "CE-6": "4001"}}, "CE-6"), []);
});

test("stock text of a dropdown row: the bracket's numbers, empty when none is known", () => {
  assert.equal(stockText(stageDrops(withDrops, "UR-8")), "12");
  assert.equal(stockText(stageDrops(withDrops, "UR-7")), "");
  assert.equal(stockText(stageDrops(withDrops, "PR-A-1")), "5&-- / 2&7 / --&1");
  assert.equal(stockText(stageDrops(withDrops, "PR-B-1")), "");
  assert.equal(stockText(stageDrops(withDrops, "CE-6")), "");
  assert.equal(stockText([]), "");
});

test("dropdown filter: value and description, never the stock number", () => {
  const rows = [
    {value: "UR-8", text: "Event", end: "12"},
    {value: "1-7", text: "", end: "120"},
    {value: "PR-A-1", text: "奶/盾芯片", end: "5&-- / 2&7 / --&1"},
  ];
  assert.deepEqual(matchRows(rows, "").map((row) => row.value), ["UR-8", "1-7", "PR-A-1"]);
  assert.deepEqual(matchRows(rows, "ur").map((row) => row.value), ["UR-8"]);
  assert.deepEqual(matchRows(rows, "芯片").map((row) => row.value), ["PR-A-1"]);
  assert.deepEqual(matchRows(rows, "12").map((row) => row.value), []);
  assert.deepEqual(matchRows(rows, " 1-7 ").map((row) => row.value), ["1-7"]);
});

// The game's stage table (DESIGN 6.4) where MAA's data names no item: separate items, each with its own count.
const withTable = {
  ...withDrops,
  options: [
    ...withDrops.options.filter((entry) => entry.value !== "UR-3"), // UR-3 is typed by hand here
    event("UR-5", {drops: [], drop_text: "每理智0.7玉", table_drops: ["30012", "30022"]}),
    event("UR-6", {drops: [], drop_text: "", table_drops: ["30022", "30052"]}),
    event("UR-2", {drops: [], drop_text: "", table_drops: ["31013", "99999"]}),
    event("UR-9", {drops: [["30073"]], drop_text: "", table_drops: ["30012"]}), // never sent so; MAA's item still wins
    // 玉 is made from 固源岩 (30012) and 装置 (30062): a text about 玉 goes into the first one's bracket.
    event("JD-1", {drops: [], drop_text: "每理智0.7玉", table_drops: ["30022", "30012"]}),
    event("JD-2", {drops: [], drop_text: "搓玉效率0.69", table_drops: ["30022", "30062", "30052", "30012"]}),
    event("JD-3", {drops: [], drop_text: "每理智0.7玉", table_drops: ["30052", "30062"]}),
    event("JD-4", {drops: [], drop_text: "每理智0.7玉", table_drops: ["30022", "30052"]}),
    event("JD-5", {drops: [], drop_text: "代理1~9关", table_drops: ["30022", "30012"]}),
  ],
  table_drops: {"UR-3": ["30022", "30052"], "UR-1": ["30052"], "4-10": ["30012"], "XX-2": ["99999"]},
  items: {
    ...withDrops.items,
    30012: {name: name("固源岩", "Orirock Cube"), count: 540},
    30022: {name: name("糖", "Sugar"), count: 2885},
    30052: {name: {zh: "酮凝集"}, count: null},
    30062: {name: name("装置", "Device"), count: null},
    99999: {name: {}, count: 3},
  },
};

test("drop line from the stage table: each item with its count, the event's text", () => {
  initI18n(strings, "zh");
  assert.equal(dropLine(withTable, "UR-5"), "UR-5: 固源岩 (库存 540，每理智0.7玉) / 糖 (库存 2885)");
  assert.equal(dropLine(withTable, "UR-6"), "UR-6: 糖 (库存 2885) / 酮凝集 (库存 --)");
  assert.equal(dropLine(withTable, "UR-2"), "UR-2: 凝胶"); // no count known: no brackets; an id without a name is left out
  // Typed by hand: the top-level map, as for main_drops; nothing but table items and no text: no " · ".
  assert.equal(dropLine(withTable, "UR-3"), "UR-3: 糖 (库存 2885) / 酮凝集 (库存 --)");
  assert.equal(dropLine(withTable, "UR-1"), "UR-1: 酮凝集");
  assert.equal(dropLine(withTable, "UR-1-HARD"), "UR-1-HARD: 酮凝集");
  initI18n(strings, "en");
  assert.equal(dropLine(withTable, "UR-5"), "UR-5: Orirock Cube (Inv: 540, 每理智0.7玉) / Sugar (Inv: 2885)");
  assert.equal(dropLine(withTable, "UR-3"), "UR-3: Sugar (Inv: 2885) / 酮凝集 (Inv: --)");
  initI18n(strings, "zh");
});

test("a text about 玉 goes with what 玉 is made from: those items first, the text in the first one's bracket", () => {
  initI18n(strings, "zh");
  assert.equal(dropLine(withTable, "JD-1"), "JD-1: 固源岩 (库存 540，每理智0.7玉) / 糖 (库存 2885)");
  // 装置 and 固源岩 first, in the table's order; the text with the first, also when its count is not known.
  assert.equal(dropLine(withTable, "JD-2"), "JD-2: 装置 (库存 --，搓玉效率0.69) / 固源岩 (库存 540) / 糖 (库存 2885) / 酮凝集 (库存 --)");
  assert.equal(dropLine(withTable, "JD-3"), "JD-3: 装置 (每理智0.7玉) / 酮凝集"); // no count known at all
  // A text about 玉 without either item, and any other text: at the end, as before.
  assert.equal(dropLine(withTable, "JD-4"), "JD-4: 糖 (库存 2885) / 酮凝集 (库存 --) · 每理智0.7玉");
  assert.equal(dropLine(withTable, "JD-5"), "JD-5: 糖 (库存 2885) / 固源岩 (库存 540) · 代理1~9关");
  initI18n(strings, "en");
  assert.equal(dropLine(withTable, "JD-2"), "JD-2: Device (Inv: --, 搓玉效率0.69) / Orirock Cube (Inv: 540) / Sugar (Inv: 2885) / 酮凝集 (Inv: --)");
  assert.equal(dropLine(withTable, "JD-3"), "JD-3: Device (每理智0.7玉) / 酮凝集");
  initI18n(strings, "zh");
  // The row's numbers in the line's order.
  assert.equal(dropStock(withTable, "JD-1"), "540 / 2885");
  assert.equal(dropStock(withTable, "JD-2"), "-- / 540 / 2885 / --");
  assert.equal(dropStock(withTable, "JD-3"), "");
  assert.equal(dropStock(withTable, "JD-5"), "2885 / 540");
  // tableDrops keeps the table's order; a text about 玉 without table items stays as it was.
  assert.deepEqual(tableDrops(withTable, "JD-1").map((item) => item.id), ["30022", "30012"]);
  assert.equal(dropLine(withTable, "UR-4"), "UR-4: 搓玉效率0.69");
});

test("MAA's data wins over the stage table; the chip groups stay as they are", () => {
  initI18n(strings, "zh");
  assert.equal(dropLine(withTable, "UR-9"), "UR-9: 扭转醇 (库存 12)");
  assert.equal(dropLine(withTable, "4-10"), "4-10: 全新装置 (库存 1234)"); // a main drop of MAA's resource
  assert.equal(dropLine(withTable, "PR-A-1"), "PR-A-1/2: 奶&盾芯片 (库存 5&-- / 2&7 / --&1)");
  assert.equal(dropLine(withTable, "CE-6"), "CE-6: 龙门币");
  assert.equal(dropLine(withTable, "UR-4"), "UR-4: 搓玉效率0.69");
  for (const value of ["", "XX-2", "ZZ-9", "__proto__", "constructor", "toString"]) assert.equal(dropLine(withTable, value), null, value);
  assert.deepEqual(tableDrops(withTable, "UR-3"), [
    {id: "30022", name: {zh: "糖", en: "Sugar"}, count: 2885},
    {id: "30052", name: {zh: "酮凝集"}, count: null},
  ]);
  assert.deepEqual(tableDrops({...withTable, table_drops: undefined}, "UR-3"), []);
  assert.deepEqual(tableDrops(null, "UR-3"), []);
});

test("row numbers: the line's bracket, or the stage table's counts joined like groups", () => {
  assert.equal(dropStock(withTable, "UR-5"), "540 / 2885");
  assert.equal(dropStock(withTable, "UR-6"), "2885 / --");
  assert.equal(dropStock(withTable, "UR-2"), "");
  assert.equal(dropStock(withTable, "UR-9"), "12");
  assert.equal(dropStock(withTable, "PR-A-1"), "5&-- / 2&7 / --&1");
  assert.equal(dropStock(withTable, "CE-6"), "");
  assert.equal(dropStock(withDrops, "UR-8"), "12");
});

test("line parts: kept whole where a narrow screen wraps the line, joined they are the line", () => {
  initI18n(strings, "en");
  assert.deepEqual(dropParts(withTable, "UR-5"), ["UR-5: Orirock Cube (Inv: 540, 每理智0.7玉) /", "Sugar (Inv: 2885)"]);
  assert.deepEqual(dropParts(withTable, "JD-4"), ["JD-4: Sugar (Inv: 2885) /", "酮凝集 (Inv: --) ·", "每理智0.7玉"]);
  assert.deepEqual(dropParts(withTable, "UR-3"), ["UR-3: Sugar (Inv: 2885) /", "酮凝集 (Inv: --)"]);
  assert.deepEqual(dropParts(withTable, "PR-A-1"), ["PR-A-1/2: Med&Def Chip (Inv: 5&-- / 2&7 / --&1)"]);
  assert.deepEqual(dropParts(withTable, "UR-4"), ["UR-4: 搓玉效率0.69"]);
  assert.equal(dropParts(withTable, ""), null);
  for (const value of ["UR-5", "UR-6", "UR-3", "UR-9", "JD-2", "JD-4", "PR-A-1", "CE-6", "4-10", "ZZ-9"]) assert.equal(dropLine(withTable, value), dropParts(withTable, value)?.join(" ") ?? null, value);
  initI18n(strings, "zh");
});
