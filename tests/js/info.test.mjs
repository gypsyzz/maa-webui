// The quiet line a task's form shows at its top (static/js/info.js, a schema's `info`): the recruitment permits of the
// Recruit form in the page's language, from the strings of the catalog.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {initI18n} from "../../maa_webui/static/js/i18n.js";
import {infoText, knownInfo, permitsText} from "../../maa_webui/static/js/info.js";

const strings = Object.fromEntries(["zh", "en"].map((lang) => [lang, JSON.parse(readFileSync(new URL(`../../maa_webui/catalog/i18n/${lang}.json`, import.meta.url), "utf-8"))]));
const now = new Date(2026, 11, 18, 9, 30);
const at = (day, hour, minute) => new Date(2026, 11, day, hour, minute, 7).toISOString();

test("the permits: the number and when, in the page's language", () => {
  initI18n(strings, "zh");
  assert.equal(permitsText({count: 1626, at: at(18, 4, 17)}, now), "招聘许可：1626（今天 04:17）");
  assert.equal(permitsText({count: 0, at: at(17, 23, 5)}, now), "招聘许可：0（昨天 23:05）");
  assert.equal(permitsText({count: 12, at: at(2, 4, 17)}, now), "招聘许可：12（2026-12-02 04:17）");
  initI18n(strings, "en");
  assert.equal(permitsText({count: 1626, at: at(18, 4, 17)}, now), "Recruitment permits: 1626 (today 04:17)");
  assert.equal(permitsText({count: 1626, at: at(17, 4, 17)}, now), "Recruitment permits: 1626 (yesterday 04:17)");
});

test("nothing before the first reading, nor for anything else", () => {
  initI18n(strings, "zh");
  for (const doc of [null, undefined, {}, {count: null, at: null}, {count: 3, at: null}, {count: 3, at: "not a time"}, {count: -1, at: at(18, 4, 17)}, {count: 1.5, at: at(18, 4, 17)}, {count: "3", at: at(18, 4, 17)}]) {
    assert.equal(permitsText(doc, now), "", JSON.stringify(doc));
  }
});

test("the line by the schema's name; a name this page does not know shows nothing", () => {
  initI18n(strings, "zh");
  assert.equal(infoText("permits", {count: 5, at: at(18, 4, 17)}, now), "招聘许可：5（今天 04:17）");
  assert.equal(knownInfo("permits"), true);
  assert.equal(knownInfo("toString"), false);
  assert.equal(infoText("toString", {count: 5, at: at(18, 4, 17)}, now), "");
  assert.equal(infoText("nope", {count: 5}, now), "");
});
