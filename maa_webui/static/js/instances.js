// The instance selector's rules (DESIGN 12.3), without the DOM: where a box links to, what its status line says, and
// whether the list of instances has changed.

const BUSY = ["starting", "running", "stopping"];
const STATES = ["idle", ...BUSY, "offline"];

// The instance's 一键长草 on the host name this page was opened with.
export function boxHref(pageHref, port) {
  const url = new URL(pageHref);
  url.port = String(port);
  url.pathname = "/farm";
  url.search = "";
  url.hash = "";
  return url.href;
}

// The name in the box; the main instance without MAA_WEBUI_NAME gets a word for it.
export function boxName(entry, t) {
  return entry.name || (entry.main ? t("selector.main") : String(entry.port));
}

// {state, text, timer}: `state` is one of STATES or "unknown" (before the first answer); the texts are for the box.
// With its timers switched off a box shows its run state as usual and 定时已停用 in place of the next timer.
export function statusLine(entry, t, formatTime) {
  const state = entry && STATES.includes(entry.state) ? entry.state : "unknown";
  let text = t(`selector.state.${state}`);
  if (BUSY.includes(state) && entry.label) text = t("selector.with_label", {state: text, label: entry.label});
  const answered = state !== "offline" && state !== "unknown";
  let timer = "";
  if (answered && entry.enabled === false) timer = t("timers.off");
  else if (answered && entry.next_timer) timer = t("selector.next_timer", {time: formatTime(entry.next_timer)});
  return {state, text, timer};
}

// The timer switch of a box (DESIGN 12.4): it works only for an instance that answered; on unless it says off.
export function switchFor(entry) {
  const state = entry && STATES.includes(entry.state) ? entry.state : "unknown";
  return {usable: state !== "offline" && state !== "unknown", on: !entry || entry.enabled !== false};
}

// Whether two lists name the same instances in the same order (the boxes are then kept and only their status changes).
export function sameInstances(a, b) {
  return a.length === b.length && a.every((entry, index) => entry.name === b[index].name && entry.port === b[index].port && Boolean(entry.main) === Boolean(b[index].main));
}

// Rows of the 2-column grid.
export function rowsFor(count) {
  return Math.max(1, Math.ceil(count / 2));
}
