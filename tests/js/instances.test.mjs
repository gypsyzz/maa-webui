// The instance selector's rules (static/js/instances.js): links to /<slug>/farm behind the gateway, the box texts,
// when the boxes have to be built again, and the form that adds a user.

import assert from "node:assert/strict";
import test from "node:test";

import {ADD_ERRORS, addErrorText, boxHref, boxName, nameUsable, rowsFor, sameInstances, statusLine, switchFor} from "../../maa_webui/static/js/instances.js";

const STRINGS = {
  "selector.main": "Main",
  "selector.state.idle": "Idle",
  "selector.state.starting": "Starting",
  "selector.state.running": "Running",
  "selector.state.stopping": "Stopping",
  "selector.state.offline": "Offline",
  "selector.state.unknown": "Checking…",
  "selector.next_timer": "Next {time}",
  "timers.off": "Timers off",
  "selector.add.error.name_bad": "Bad name",
  "selector.add.error.name_taken": "Taken",
  "selector.add.error.too_many": "Too many",
  "selector.add.error.add_failed": "Failed",
  "selector.add.error.add_unavailable": "Unavailable",
};
const t = (key, vars) => (STRINGS[key] || key).replace(/\{(\w+)\}/g, (match, name) => (vars && name in vars ? String(vars[name]) : match));
const formatTime = (iso) => `T(${iso})`;

test("a box links to the instance's 一键长草 under its slug, on the gateway's own origin", () => {
  assert.equal(boxHref("second"), "/second/farm");
  assert.equal(boxHref("main"), "/main/farm");
  assert.equal(boxHref("a_b-1"), "/a_b-1/farm");
});

test("names: the main instance without one gets a word for it", () => {
  assert.equal(boxName({slug: "second", name: "Second device", main: false}, t), "Second device");
  assert.equal(boxName({slug: "main", name: "", main: true}, t), "Main");
  assert.equal(boxName({slug: "third", name: "", main: false}, t), "third");
});

test("the status line tells running, idle and offline apart, with the next timer and without the task names", () => {
  assert.deepEqual(statusLine({state: "running", label: "StartUp, Fight", next_timer: "2026-12-16T07:00:00+08:00"}, t, formatTime), {state: "running", text: "Running", timer: "Next T(2026-12-16T07:00:00+08:00)"});
  assert.deepEqual(statusLine({state: "starting", label: "", next_timer: null}, t, formatTime), {state: "starting", text: "Starting", timer: ""});
  assert.deepEqual(statusLine({state: "idle", label: "ignored", next_timer: null}, t, formatTime), {state: "idle", text: "Idle", timer: ""});
  assert.deepEqual(statusLine({state: "offline", label: "", next_timer: "2026-12-16T07:00:00+08:00"}, t, formatTime), {state: "offline", text: "Offline", timer: ""});
  assert.deepEqual(statusLine({name: "x", slug: "x"}, t, formatTime), {state: "unknown", text: "Checking…", timer: ""}, "before the first answer");
  assert.equal(statusLine({state: "weird"}, t, formatTime).state, "unknown");
});

test("the boxes are built again only when the instances change", () => {
  const list = [{slug: "main", name: "", main: true}, {slug: "second", name: "second", main: false}];
  assert.ok(sameInstances(list, [{slug: "main", name: "", main: true, state: "idle"}, {slug: "second", name: "second", main: false, state: "offline"}]));
  assert.ok(!sameInstances(list, list.slice(0, 1)));
  assert.ok(!sameInstances(list, [list[0], {slug: "third", name: "second", main: false}]));
  assert.ok(!sameInstances(list, [list[0], {slug: "second", name: "Second", main: false}]));
  assert.ok(!sameInstances(list, [{...list[0], main: false}, list[1]]));
});

test("two columns: rows for N instances", () => {
  assert.deepEqual([1, 2, 3, 4, 5, 8].map(rowsFor), [1, 1, 2, 2, 3, 4]);
  assert.equal(rowsFor(0), 1);
});

test("timers switched off: the run state as usual, and Timers off in place of the next timer", () => {
  const next = "2026-12-16T07:00:00+08:00";
  assert.deepEqual(statusLine({state: "idle", label: "", next_timer: null, enabled: false}, t, formatTime), {state: "idle", text: "Idle", timer: "Timers off"});
  assert.deepEqual(statusLine({state: "running", label: "GreenTicket", next_timer: next, enabled: false}, t, formatTime), {state: "running", text: "Running", timer: "Timers off"});
  assert.deepEqual(statusLine({state: "idle", label: "", next_timer: next, enabled: true}, t, formatTime), {state: "idle", text: "Idle", timer: "Next T(2026-12-16T07:00:00+08:00)"});
  assert.equal(statusLine({state: "idle", next_timer: null, enabled: true}, t, formatTime).timer, "", "on, but no timer ticked");
  assert.equal(statusLine({state: "offline", enabled: false}, t, formatTime).timer, "", "offline says nothing about timers");
});

test("the switch on a box works only for an instance that answered, also without any timer", () => {
  assert.deepEqual(switchFor({state: "idle", next_timer: null, enabled: true}), {usable: true, on: true});
  assert.deepEqual(switchFor({state: "running", enabled: false}), {usable: true, on: false});
  assert.deepEqual(switchFor({state: "idle"}), {usable: true, on: true}, "an older instance: on");
  assert.deepEqual(switchFor({state: "offline", enabled: null}), {usable: false, on: true});
  assert.deepEqual(switchFor({name: "x", slug: "x"}), {usable: false, on: true}, "before the first answer");
  assert.deepEqual(switchFor(null), {usable: false, on: true});
});

test("添加 can be pressed once something besides white space is typed", () => {
  assert.ok(nameUsable("Bob"));
  assert.ok(nameUsable("  张三 "));
  for (const text of ["", " ", "\t \u3000", null, undefined, 5]) assert.ok(!nameUsable(text), JSON.stringify(text));
});

test("a refused name: the page's own words for a known code, else the server's message", () => {
  const fallback = (error) => `server: ${error.message}`;
  const refused = (code, message = "from the server") => ({message, body: {error: message, ...(code === undefined ? {} : {code})}});
  assert.deepEqual(
    ADD_ERRORS.map((code) => addErrorText(refused(code), t, fallback)),
    ["Bad name", "Taken", "Too many", "Failed", "Unavailable"],
  );
  assert.equal(addErrorText(refused(undefined, "name is required"), t, fallback), "server: name is required");
  assert.equal(addErrorText(refused("something_new"), t, fallback), "server: from the server", "a code the page does not know");
  assert.equal(addErrorText(refused(7), t, fallback), "server: from the server");
  assert.equal(addErrorText({message: "Cannot reach the server", body: null}, t, fallback), "server: Cannot reach the server", "no answer at all");
  assert.equal(addErrorText(new Error("boom"), t, fallback), "server: boom");
});
