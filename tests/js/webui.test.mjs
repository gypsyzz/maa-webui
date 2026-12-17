// The web UI's own updates on the page (static/js/webui.js): the label of the top row, the reload after an update, the
// release notes as text, the day of the last automatic update and the steps of an update.

import assert from "node:assert/strict";
import test from "node:test";

import {blockedText, needsReload, noteBlocks, stepList, topNotice, updateOutcome, whenParts} from "../../maa_webui/static/js/webui.js";

test("the label says a new web UI version first, else a failed automatic MAA update", () => {
  assert.deepEqual(topNotice({webui_latest: "0.3.0", maa_update_failed: true}), {kind: "webui", version: "0.3.0"});
  assert.deepEqual(topNotice({webui_latest: null, maa_update_failed: true}), {kind: "maa_failed"});
  assert.equal(topNotice({webui_latest: null, maa_update_failed: false}), null);
  assert.equal(topNotice({webui_latest: "", maa_update_failed: "yes"}), null);
  assert.equal(topNotice(null), null);
});

test("a page loads again only when the server runs another version", () => {
  assert.equal(needsReload("0.2.0", "0.3.0"), true);
  assert.equal(needsReload("0.2.0", "0.2.0"), false);
  assert.equal(needsReload("0.2.0", undefined), false, "a state without a version (an older server, a partial event)");
  assert.equal(needsReload("", "0.3.0"), false, "a page without its version");
});

test("release notes are text blocks: paragraphs with their line breaks, list items and headings", () => {
  const notes = "## What's new\r\n\r\nThe update section has two parts.\nIt says why.\n\n- one\n* two\n  continued\n1. three\n\n<b>not html</b>";
  assert.deepEqual(noteBlocks(notes), [
    {kind: "heading", text: "What's new"},
    {kind: "text", lines: ["The update section has two parts.", "It says why."]},
    {kind: "list", items: ["one", "two continued", "three"]},
    {kind: "text", lines: ["<b>not html</b>"]},
  ]);
  assert.deepEqual(noteBlocks(""), []);
  assert.deepEqual(noteBlocks(null), []);
});

test("the last automatic update says today, yesterday or the date, in local time", () => {
  const now = new Date(2026, 11, 18, 9, 30);
  assert.deepEqual(whenParts(new Date(2026, 11, 18, 0, 5).toISOString(), now), {day: "today", date: "2026-12-18", time: "00:05"});
  assert.deepEqual(whenParts(new Date(2026, 11, 17, 20, 7).toISOString(), now), {day: "yesterday", date: "2026-12-17", time: "20:07"});
  assert.deepEqual(whenParts(new Date(2026, 11, 1, 20, 7).toISOString(), now), {day: "date", date: "2026-12-01", time: "20:07"});
  assert.equal(whenParts("not a time", now), null);
  assert.equal(whenParts(null, now), null);
});

test("why the update button is off, with what the sentence names", () => {
  assert.equal(blockedText({ok: true}), null);
  assert.equal(blockedText(null), null);
  assert.deepEqual(blockedText({ok: false, reason: "dirty", count: 2, commands: []}), {key: "webui.blocked.dirty", vars: {tag: "", count: 2, found: "", repo: "", reason: "dirty"}});
  assert.equal(blockedText({ok: false, reason: "unreleased", tag: "v0.3.0"}).vars.tag, "v0.3.0");
  assert.equal(blockedText({ok: false, reason: "something new"}).key, "webui.blocked.other");
});

test("the last update: running, done, gone back or failed before anything changed", () => {
  assert.deepEqual(updateOutcome(null), {kind: "none"});
  assert.deepEqual(updateOutcome({status: "running", to: "0.3.0"}), {kind: "running", to: "0.3.0"});
  assert.equal(updateOutcome({status: "done", to: "0.3.0", finished_at: "2026-12-18T10:00:00+08:00"}).kind, "done");
  const back = updateOutcome({status: "failed", to: "0.3.0", from: "0.2.0", reason: "the new version does not start", rolled_back: true, rollback_problems: ["x"]});
  assert.deepEqual([back.kind, back.reason, back.problems], ["back", "the new version does not start", ["x"]]);
  assert.equal(updateOutcome({status: "failed", to: "0.3.0", rolled_back: false}).kind, "failed");
});

test("the steps keep their order, and an unknown state counts as pending", () => {
  const update = {steps: [{name: "fetch", state: "done"}, {name: "verify", state: "running"}, {name: "merge", state: "weird"}, {state: "done"}]};
  assert.deepEqual(stepList(update), [{name: "fetch", state: "done"}, {name: "verify", state: "running"}, {name: "merge", state: "pending"}]);
  assert.deepEqual(stepList(null), []);
});

test("a link's address in the page's language", async () => {
  const {linkUrl} = await import("../../maa_webui/static/js/webui.js");
  assert.equal(linkUrl("https://maa.plus", "en"), "https://maa.plus");
  assert.equal(linkUrl({zh: "https://x/FEATURES.md", en: "https://x/FEATURES.en.md"}, "en"), "https://x/FEATURES.en.md");
  assert.equal(linkUrl({zh: "https://x/FEATURES.md", en: "https://x/FEATURES.en.md"}, "zh"), "https://x/FEATURES.md");
  assert.equal(linkUrl({zh: "https://x/FEATURES.md"}, "en"), "https://x/FEATURES.md");
  assert.equal(linkUrl(null, "zh"), "");
});
