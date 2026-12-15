// Dot-path helpers: numeric segments are object keys, deletes prune only what they empty, JSON equality keeps bools apart.
// Run with: node --test tests/js/

import assert from "node:assert/strict";
import test from "node:test";

import {clone, deletePath, getPath, hasPath, jsonEqual, setPath} from "../../maa_webui/static/js/paths.js";

test("get and has read nested keys, numeric segments are object keys", () => {
  const params = {recruitment_time: {3: 540, 4: 480}, list: [10, 20], flag: false, empty: null};
  assert.equal(getPath(params, "recruitment_time.3"), 540);
  assert.equal(hasPath(params, "recruitment_time.4"), true);
  assert.equal(hasPath(params, "recruitment_time.5"), false);
  // An array is not an object: index segments do not reach into it.
  assert.equal(hasPath(params, "list.0"), false);
  assert.equal(getPath(params, "list.0", "fallback"), "fallback");
  assert.equal(hasPath(params, "flag"), true);
  assert.equal(getPath(params, "flag"), false);
  assert.equal(hasPath(params, "empty"), true);
  assert.equal(getPath(params, "empty", "x"), null);
  assert.equal(hasPath(params, "missing.deeper"), false);
  // Inherited properties are not keys.
  assert.equal(hasPath(params, "toString"), false);
  assert.equal(hasPath({}, "constructor"), false);
});

test("set creates objects (not arrays) for numeric segments and replaces non-objects in the way", () => {
  const params = {};
  setPath(params, "recruitment_time.3", 300);
  assert.deepEqual(params, {recruitment_time: {3: 300}});
  assert.equal(Array.isArray(params.recruitment_time), false);
  assert.deepEqual(Object.keys(params.recruitment_time), ["3"]);

  const blocked = {a: 5, b: [1, 2]};
  setPath(blocked, "a.x", 1);
  setPath(blocked, "b.0", "z");
  assert.deepEqual(blocked, {a: {x: 1}, b: {0: "z"}});

  const kept = {drops: {30011: 2}, other: true};
  setPath(kept, "drops.30012", 4);
  assert.deepEqual(kept, {drops: {30011: 2, 30012: 4}, other: true});
});

test("set does not reach the prototype", () => {
  const params = {};
  setPath(params, "__proto__.polluted", 1);
  assert.equal({}.polluted, undefined);
  assert.equal(Object.prototype.hasOwnProperty.call(params, "__proto__"), true);
  assert.equal(getPath(params, "__proto__.polluted"), 1);
});

test("delete prunes parents emptied by the removal, keeps ones that were already empty", () => {
  const params = {a: {b: {c: 1}}, keep: {}, x: 1};
  assert.equal(deletePath(params, "a.b.c"), true);
  assert.deepEqual(params, {keep: {}, x: 1});

  const siblings = {a: {b: 1, c: 2}};
  deletePath(siblings, "a.b");
  assert.deepEqual(siblings, {a: {c: 2}});

  const numeric = {recruitment_time: {3: 540}};
  deletePath(numeric, "recruitment_time.3");
  assert.deepEqual(numeric, {});

  assert.equal(deletePath({a: 1}, "a.b"), false);
  assert.equal(deletePath({a: {}}, "a.b"), false);
  assert.equal(deletePath({}, "missing"), false);
});

test("jsonEqual: bools never equal numbers, objects ignore key order, undefined is null", () => {
  assert.equal(jsonEqual(true, 1), false);
  assert.equal(jsonEqual(0, false), false);
  assert.equal(jsonEqual(1, 1.0), true);
  assert.equal(jsonEqual("1", 1), false);
  assert.equal(jsonEqual([1, [true]], [1, [true]]), true);
  assert.equal(jsonEqual([1, 2], [2, 1]), false);
  assert.equal(jsonEqual({a: 1, b: {c: null}}, {b: {c: null}, a: 1}), true);
  assert.equal(jsonEqual({a: 1}, {a: 1, b: 2}), false);
  assert.equal(jsonEqual({a: undefined}, {b: undefined}), false);
  assert.equal(jsonEqual(null, undefined), true);
  assert.equal(jsonEqual([], {}), false);
});

test("clone is deep", () => {
  const original = {a: {b: [1, {c: 2}]}};
  const copy = clone(original);
  copy.a.b[1].c = 3;
  assert.equal(original.a.b[1].c, 2);
  assert.equal(clone(undefined), undefined);
});
