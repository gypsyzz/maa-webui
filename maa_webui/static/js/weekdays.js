// A task's weekday schedule (DESIGN section 4): ISO weekday numbers, 1 = Monday … 7 = Sunday, sorted, no duplicates.
// All seven is the default and means "no schedule"; an empty list means the queue never runs the task.

export const WEEKDAYS = [1, 2, 3, 4, 5, 6, 7];

// The days a task runs in the queue; a task without the key runs every day.
export function taskWeekdays(task) {
  return Array.isArray(task && task.weekdays) ? task.weekdays : WEEKDAYS.slice();
}

// `days` with `day` ticked (`on`) or not, as a new sorted list.
export function setWeekday(days, day, on) {
  const chosen = new Set(days);
  if (on) chosen.add(day);
  else chosen.delete(day);
  return WEEKDAYS.filter((value) => chosen.has(value));
}
