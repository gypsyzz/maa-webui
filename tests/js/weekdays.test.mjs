// A task's weekday schedule (static/js/weekdays.js): all seven days by default, Monday first, sorted lists.

import assert from "node:assert/strict";
import test from "node:test";

import {WEEKDAYS, setWeekday, taskWeekdays} from "../../maa_webui/static/js/weekdays.js";

test("the week starts on Monday (1) and ends on Sunday (7)", () => {
  assert.deepEqual(WEEKDAYS, [1, 2, 3, 4, 5, 6, 7]);
});

test("a task without the key runs every day; a stored list is used as it is", () => {
  const every = taskWeekdays({type: "Fight"});
  assert.deepEqual(every, WEEKDAYS);
  every.pop();
  assert.deepEqual(WEEKDAYS, [1, 2, 3, 4, 5, 6, 7], "the default is a copy");
  assert.deepEqual(taskWeekdays({weekdays: [6, 7]}), [6, 7]);
  assert.deepEqual(taskWeekdays({weekdays: []}), []);
  assert.deepEqual(taskWeekdays({weekdays: "1-7"}), WEEKDAYS);
});

test("ticking and unticking keeps the list sorted, without duplicates", () => {
  assert.deepEqual(setWeekday(WEEKDAYS, 3, false), [1, 2, 4, 5, 6, 7]);
  assert.deepEqual(setWeekday([6], 1, true), [1, 6]);
  assert.deepEqual(setWeekday([1, 6], 6, true), [1, 6]);
  assert.deepEqual(setWeekday([2], 2, false), []);
  const days = [5];
  setWeekday(days, 1, true);
  assert.deepEqual(days, [5], "the input is not changed");
});
