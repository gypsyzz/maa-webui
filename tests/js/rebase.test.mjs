// The page's queue against the server's own change (static/js/rebase.js, DESIGN 9.6): after a completed base shift the
// server moves an Infrast task's plan_index on, and the page takes that number and keeps its unsaved edits.

import assert from "node:assert/strict";
import test from "node:test";

import {applyPlanIndex, planIndexChanges} from "../../maa_webui/static/js/rebase.js";

const infrast = (id, planIndex, extra = {}) => ({id, type: "Infrast", name: "", enabled: true, weekdays: [1, 2, 3, 4, 5, 6, 7], params: {mode: 10000, filename: "two.json", ...(planIndex === undefined ? {} : {plan_index: planIndex}), ...extra}});
const fight = (stage = "1-7") => ({id: "f", type: "Fight", name: "", enabled: true, weekdays: [1, 2, 3, 4, 5, 6, 7], params: {stage}});
const copy = (value) => structuredClone(value);

test("the server's new plan_index is taken; the page's other edits stay", () => {
  const base = [fight(), infrast("a", 0)];
  const local = copy(base);
  local[0].params.stage = "CE-6"; // not saved yet
  local[1].params.threshold = 0.5;
  local.push(infrast("new", 1)); // added here
  const server = [fight(), infrast("a", 1)];
  const changes = planIndexChanges(base, local, server);
  assert.deepEqual(changes, [{id: "a", value: 1}]);
  const held = local[1];
  applyPlanIndex(local, changes);
  assert.equal(local[1], held, "changed in place: the views keep their objects");
  assert.deepEqual(local[1].params, {mode: 10000, filename: "two.json", plan_index: 1, threshold: 0.5});
  assert.equal(local[0].params.stage, "CE-6");
  assert.equal(local[2].params.plan_index, 1);
});

test("an absent plan_index is 0's place: added, and removed again", () => {
  assert.deepEqual(planIndexChanges([infrast("a")], [infrast("a")], [infrast("a", 1)]), [{id: "a", value: 1}]);
  const changes = planIndexChanges([infrast("a", 1)], [infrast("a", 1)], [infrast("a")]);
  assert.deepEqual(changes, [{id: "a", value: undefined}]);
  const local = [infrast("a", 1)];
  applyPlanIndex(local, changes);
  assert.equal(Object.prototype.hasOwnProperty.call(local[0].params, "plan_index"), false);
});

test("the page's own plan_index wins; a task deleted or moved here is no problem", () => {
  const base = [infrast("a", 0), infrast("b", 2)];
  const server = [infrast("a", 1), infrast("b", 0)];
  assert.deepEqual(planIndexChanges(base, [infrast("a", 3), infrast("b", 2)], server), [{id: "b", value: 0}]);
  assert.deepEqual(planIndexChanges(base, [infrast("b", 2)], server), [{id: "b", value: 0}], "a deleted here");
  assert.deepEqual(planIndexChanges(base, [infrast("b", 2), infrast("a", 0)], server), [{id: "a", value: 1}, {id: "b", value: 0}], "reordered here");
  assert.deepEqual(planIndexChanges(base, copy(base), copy(base)), [], "nothing changed");
});

test("any other change on the server is a conflict, as before", () => {
  const base = [fight(), infrast("a", 0)];
  const cases = {
    "another param": [fight("CE-6"), infrast("a", 1)],
    "a name": [fight(), {...infrast("a", 1), name: "Day"}],
    "enabled": [{...fight(), enabled: false}, infrast("a", 0)],
    "weekdays": [fight(), {...infrast("a", 0), weekdays: [6, 7]}],
    "the order": [infrast("a", 0), fight()],
    "a task added": [fight(), infrast("a", 1), infrast("b", 0)],
    "a task removed": [infrast("a", 1)],
    "another id": [fight(), infrast("x", 1)],
  };
  for (const [name, server] of Object.entries(cases)) assert.equal(planIndexChanges(base, copy(base), server), null, name);
  assert.equal(planIndexChanges(undefined, [], []), null);
  assert.equal(planIndexChanges([], [], undefined), null);
});
