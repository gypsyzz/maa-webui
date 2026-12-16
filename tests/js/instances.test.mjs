// The instance selector's rules (static/js/instances.js): links on the page's own host name, the box texts, and when
// the boxes have to be built again.

import assert from "node:assert/strict";
import test from "node:test";

import {boxHref, boxName, rowsFor, sameInstances, statusLine, switchFor} from "../../maa_webui/static/js/instances.js";

const STRINGS = {
  "selector.main": "Main",
  "selector.state.idle": "Idle",
  "selector.state.starting": "Starting",
  "selector.state.running": "Running",
  "selector.state.stopping": "Stopping",
  "selector.state.offline": "Offline",
  "selector.state.unknown": "Checking…",
  "selector.with_label": "{state}: {label}",
  "selector.next_timer": "Next {time}",
  "timers.off": "Timers off",
};
const t = (key, vars) => (STRINGS[key] || key).replace(/\{(\w+)\}/g, (match, name) => (vars && name in vars ? String(vars[name]) : match));
const formatTime = (iso) => `T(${iso})`;

test("a box links to the instance's 一键长草 on the host name of this page", () => {
  assert.equal(boxHref("http://192.0.2.5:6001/?lang=en#x", 6002), "http://192.0.2.5:6002/farm");
  assert.equal(boxHref("http://192.0.2.5:6001/", 6001), "http://192.0.2.5:6001/farm");
  assert.equal(boxHref("http://maa.example/", 6003), "http://maa.example:6003/farm");
  assert.equal(boxHref("http://[::1]:6001/", 6004), "http://[::1]:6004/farm");
});

test("names: the main instance without one gets a word for it", () => {
  assert.equal(boxName({name: "second", port: 6002, main: false}, t), "second");
  assert.equal(boxName({name: "", port: 6001, main: true}, t), "Main");
  assert.equal(boxName({name: "", port: 6002, main: false}, t), "6002");
});

test("the status line tells running, idle and offline apart, with the label and the next timer", () => {
  assert.deepEqual(statusLine({state: "running", label: "StartUp, Fight", next_timer: "2026-12-16T07:00:00+08:00"}, t, formatTime), {state: "running", text: "Running: StartUp, Fight", timer: "Next T(2026-12-16T07:00:00+08:00)"});
  assert.deepEqual(statusLine({state: "starting", label: "", next_timer: null}, t, formatTime), {state: "starting", text: "Starting", timer: ""});
  assert.deepEqual(statusLine({state: "idle", label: "ignored", next_timer: null}, t, formatTime), {state: "idle", text: "Idle", timer: ""});
  assert.deepEqual(statusLine({state: "offline", label: "", next_timer: "2026-12-16T07:00:00+08:00"}, t, formatTime), {state: "offline", text: "Offline", timer: ""});
  assert.deepEqual(statusLine({name: "x", port: 1}, t, formatTime), {state: "unknown", text: "Checking…", timer: ""}, "before the first answer");
  assert.equal(statusLine({state: "weird"}, t, formatTime).state, "unknown");
});

test("the boxes are built again only when the instances change", () => {
  const list = [{name: "", port: 6001, main: true}, {name: "second", port: 6002, main: false}];
  assert.ok(sameInstances(list, [{name: "", port: 6001, main: true, state: "idle"}, {name: "second", port: 6002, main: false, state: "offline"}]));
  assert.ok(!sameInstances(list, list.slice(0, 1)));
  assert.ok(!sameInstances(list, [list[0], {name: "second", port: 6003, main: false}]));
  assert.ok(!sameInstances(list, [list[0], {name: "Second", port: 6002, main: false}]));
});

test("two columns: rows for N instances", () => {
  assert.deepEqual([1, 2, 3, 4, 5, 8].map(rowsFor), [1, 1, 2, 2, 3, 4]);
  assert.equal(rowsFor(0), 1);
});

test("timers switched off: the run state as usual, and Timers off in place of the next timer", () => {
  const next = "2026-12-16T07:00:00+08:00";
  assert.deepEqual(statusLine({state: "idle", label: "", next_timer: null, enabled: false}, t, formatTime), {state: "idle", text: "Idle", timer: "Timers off"});
  assert.deepEqual(statusLine({state: "running", label: "GreenTicket", next_timer: next, enabled: false}, t, formatTime), {state: "running", text: "Running: GreenTicket", timer: "Timers off"});
  assert.deepEqual(statusLine({state: "idle", label: "", next_timer: next, enabled: true}, t, formatTime), {state: "idle", text: "Idle", timer: "Next T(2026-12-16T07:00:00+08:00)"});
  assert.equal(statusLine({state: "idle", next_timer: null, enabled: true}, t, formatTime).timer, "", "on, but no timer ticked");
  assert.equal(statusLine({state: "offline", enabled: false}, t, formatTime).timer, "", "offline says nothing about timers");
});

test("the switch on a box works only for an instance that answered, also without any timer", () => {
  assert.deepEqual(switchFor({state: "idle", next_timer: null, enabled: true}), {usable: true, on: true});
  assert.deepEqual(switchFor({state: "running", enabled: false}), {usable: true, on: false});
  assert.deepEqual(switchFor({state: "idle"}), {usable: true, on: true}, "an older instance: on");
  assert.deepEqual(switchFor({state: "offline", enabled: null}), {usable: false, on: true});
  assert.deepEqual(switchFor({name: "x", port: 1}), {usable: false, on: true}, "before the first answer");
  assert.deepEqual(switchFor(null), {usable: false, on: true});
});
