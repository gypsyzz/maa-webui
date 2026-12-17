// The page's copy of the queue against a change the server made to it by itself: the next base plan after a base shift
// (DESIGN 9.6), which changes an Infrast task's plan_index and with it the queue's rev. The page keeps `base`, the
// server's tasks at its rev, so it can tell that change from its own unsaved edits.

import {clone, deletePath, getPath, hasPath, isObject, jsonEqual} from "./paths.js";

const KEY = "plan_index";

function withoutPlanIndex(task) {
  if (!isObject(task.params) || !hasPath(task.params, KEY)) return task;
  const params = {...task.params};
  delete params[KEY];
  return {...task, params};
}

function samePlanIndex(left, right) {
  return hasPath(left, `params.${KEY}`) === hasPath(right, `params.${KEY}`) && jsonEqual(getPath(left, `params.${KEY}`), getPath(right, `params.${KEY}`));
}

// What to change in `local` (the page's tasks: base plus unsaved edits) when `server` differs from `base` only in the
// plan_index of tasks: [{id, value}] (value undefined: no plan_index), the server's value for each task whose number the
// page has not changed itself; the page's own edits win. null when the server changed anything else: a real conflict.
export function planIndexChanges(base, local, server) {
  if (!Array.isArray(base) || !Array.isArray(server) || base.length !== server.length) return null;
  const changes = [];
  for (let index = 0; index < base.length; index++) {
    const before = base[index];
    const after = server[index];
    if (!isObject(before) || !isObject(after) || before.id !== after.id || !jsonEqual(withoutPlanIndex(before), withoutPlanIndex(after))) return null;
    if (samePlanIndex(before, after)) continue;
    const mine = (Array.isArray(local) ? local : []).find((task) => isObject(task) && task.id === after.id);
    if (mine && samePlanIndex(mine, before)) changes.push({id: after.id, value: getPath(after, `params.${KEY}`)});
  }
  return changes;
}

// Make the changes in place, so the objects the views hold stay the page's tasks.
export function applyPlanIndex(tasks, changes) {
  for (const {id, value} of changes) {
    const task = tasks.find((item) => isObject(item) && item.id === id);
    if (!task) continue;
    if (!isObject(task.params)) task.params = {};
    if (value === undefined) deletePath(task.params, KEY);
    else task.params[KEY] = clone(value);
  }
}
