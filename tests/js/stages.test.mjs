// Stage suggestions and the note under the stage field (static/js/stages.js), on a response shaped like
// GET /api/options/stages for client type Official on Tuesday 2026-12-15: the DS event is open, DS-6 is missing from
// the resource, XY-8 belongs to an event that starts later.

import assert from "node:assert/strict";
import test from "node:test";

import {EVENT_CODE_RE, stageNote, visibleStages} from "../../maa_webui/static/js/stages.js";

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
