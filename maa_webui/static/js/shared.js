// Settings an entry of 自动战斗 shares with the task list (DESIGN 7.4; the entry has `shared_with_list`, 自动肉鸽 today).
// One place holds them at any moment: while the list has a task of the entry's type, the first one (list order, ticked
// or not) holds them in its params; otherwise the entry's own options (config.niuza.options[value]) do. The server keeps
// the second when the list's last such task goes (store.kept_settings); the page starts a new first task from it.
// Pure: no DOM, so tests/js/ can run it under node.

import {clone, isObject} from "./paths.js";

// The catalog's sharing entries, by task type.
export function sharedEntries(entries) {
  const result = new Map();
  for (const entry of entries || []) if (entry && entry.shared_with_list === true && !result.has(entry.task_type)) result.set(entry.task_type, entry);
  return result;
}

// The task whose params an entry shows: the list's first of its type.
export function sharedTask(tasks, type) {
  return (tasks || []).find((task) => isObject(task) && task.type === type) || null;
}

export function countOfType(tasks, type) {
  return (tasks || []).filter((task) => isObject(task) && task.type === type).length;
}

// The entry a task of the list shares its settings with, when it is the first of a sharing type; else null.
export function entrySharing(task, tasks, entries) {
  if (!isObject(task)) return null;
  const entry = sharedEntries(entries).get(task.type);
  return entry && sharedTask(tasks, task.type) === task ? entry : null;
}

// Params of a task the page adds to the list: for a sharing type the list does not have yet, the entry's own settings
// (so the new first task starts with what the tab showed), else the type's defaults.
export function newTaskParams(type, tasks, entries, niuzaOptions, defaults) {
  const entry = sharedEntries(entries).get(type);
  const own = entry && isObject(niuzaOptions) ? niuzaOptions[entry.value] : undefined;
  if (entry && !sharedTask(tasks, type) && isObject(own)) return clone(own);
  return clone(isObject(defaults) ? defaults : {});
}

// Sharing types that `before` has and `after` lacks: the server has just moved their settings to the entries.
export function goneTypes(before, after, entries) {
  return [...sharedEntries(entries).keys()].filter((type) => sharedTask(before, type) && !sharedTask(after, type));
}
