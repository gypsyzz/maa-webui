// Log resume logic without a browser: lines are taken once and in order by `seq`, a new `boot` starts over,
// and the kept history is capped. Also the URL -> view mapping of the router.
// Run with: node --test tests/js/

import assert from "node:assert/strict";
import test from "node:test";

import {LogStore, MAX_LINES} from "../../maa_webui/static/js/log.js";
import {VIEW_PATHS, hasSideColumn, viewHref, viewOfPath} from "../../maa_webui/static/js/router.js";

function fakeView() {
  return {pushed: [], resets: 0, push(line) { this.pushed.push(line.seq); }, reset() { this.resets += 1; this.pushed = []; }};
}

const line = (seq, text = `line ${seq}`) => ({seq, ts: "2026-01-02T03:04:05+00:00", level: "info", text});

test("lines are taken once, in seq order, after the last one seen", () => {
  const store = new LogStore();
  const view = fakeView();
  store.views.add(view);
  store.hello({boot: "a", last_seq: 0});
  for (const seq of [1, 2, 3]) store.add(line(seq));
  // A reconnect that replays lines already seen must not show them twice.
  for (const seq of [2, 3, 4]) store.add(line(seq));
  store.add({seq: "5"});
  store.add(null);
  assert.deepEqual(view.pushed, [1, 2, 3, 4]);
  assert.equal(store.lastSeq, 4);
});

test("same boot on reconnect keeps the log; a new boot clears it and starts from seq 1", () => {
  const store = new LogStore();
  const view = fakeView();
  store.views.add(view);
  store.hello({boot: "a", last_seq: 0});
  for (const seq of [1, 2, 3]) store.add(line(seq));
  store.hello({boot: "a", last_seq: 3});
  assert.equal(view.resets, 0);
  assert.equal(store.lastSeq, 3);

  store.hello({boot: "b", last_seq: 1});
  assert.equal(view.resets, 1);
  assert.equal(store.lastSeq, 0);
  assert.equal(store.lines.length, 0);
  store.add(line(1, "new process"));
  assert.deepEqual(view.pushed, [1]);
  assert.equal(store.boot, "b");
});

test("a hello without boot (older server) changes nothing", () => {
  const store = new LogStore();
  store.add(line(1));
  store.hello({last_seq: 1});
  store.hello(null);
  assert.equal(store.boot, null);
  assert.equal(store.lastSeq, 1);
});

test("kept history is capped", () => {
  const store = new LogStore();
  for (let seq = 1; seq <= MAX_LINES + 50; seq++) store.add(line(seq));
  assert.equal(store.lines.length, MAX_LINES);
  assert.equal(store.lines[0].seq, 51);
});

test("router maps paths to views", () => {
  assert.equal(viewOfPath("/"), "farm"); // without an instance selector, / shows 一键长草 too
  assert.equal(viewOfPath("/farm"), "farm");
  assert.equal(viewOfPath("/niuza"), "niuza");
  assert.equal(viewOfPath("/niuza/"), "niuza");
  assert.equal(viewOfPath("/battle"), "battle");
  assert.equal(viewOfPath("/settings"), "settings");
  assert.equal(viewOfPath("/unknown"), "farm");
  assert.deepEqual(VIEW_PATHS, {farm: "/farm", battle: "/battle", niuza: "/niuza", settings: "/settings"});
});

test("behind the gateway the router reads and writes addresses under the prefix", () => {
  assert.equal(viewOfPath("/second/niuza", "/second"), "niuza");
  assert.equal(viewOfPath("/second/settings/", "/second"), "settings");
  assert.equal(viewOfPath("/second", "/second"), "farm");
  assert.equal(viewOfPath("/second/", "/second"), "farm");
  assert.equal(viewOfPath("/secondary/settings", "/second"), "farm", "only the whole first segment is the prefix");
  assert.equal(viewOfPath("/settings", "/second"), "settings");
  assert.equal(viewHref("niuza", "/second"), "/second/niuza");
  assert.equal(viewHref("battle", "/second"), "/second/battle");
  assert.equal(viewOfPath("/second/battle", "/second"), "battle");
  assert.equal(viewHref("farm", ""), "/farm");
});

test("the side column (log, screenshot auto-refresh) is on every view but settings", () => {
  assert.equal(hasSideColumn("farm"), true);
  assert.equal(hasSideColumn("niuza"), true);
  assert.equal(hasSideColumn("battle"), true);
  assert.equal(hasSideColumn(viewOfPath("/niuza")), true);
  assert.equal(hasSideColumn("settings"), false);
  assert.equal(hasSideColumn("unknown"), false);
});
