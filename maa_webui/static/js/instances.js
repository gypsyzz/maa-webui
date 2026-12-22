// The instance selector's rules (DESIGN 12.3), without the DOM: where a box links to, what its status line says, and
// whether the list of instances has changed. The selector is the gateway's page (DESIGN 12.5); an instance is /<slug>.

const STATES = ["idle", "starting", "running", "stopping", "offline"];

// The instance's 一键长草 behind the gateway.
export function boxHref(slug) {
  return `/${encodeURIComponent(slug)}/farm`;
}

// The name in the box; the main instance without MAA_WEBUI_NAME gets a word for it.
export function boxName(entry, t) {
  return entry.name || (entry.main ? t("selector.main") : entry.slug);
}

// {state, text, timer}: `state` is one of STATES or "unknown" (before the first answer); the texts are for the box.
// With its timers switched off a box shows its run state as usual and 定时已停用 in place of the next timer.
export function statusLine(entry, t, formatTime) {
  const state = entry && STATES.includes(entry.state) ? entry.state : "unknown";
  const text = t(`selector.state.${state}`);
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
  return a.length === b.length && a.every((entry, index) => entry.slug === b[index].slug && entry.name === b[index].name && Boolean(entry.main) === Boolean(b[index].main));
}

// Rows of the 2-column grid.
export function rowsFor(count) {
  return Math.max(1, Math.ceil(count / 2));
}

// 添加用户 (DESIGN 12.3, 12.5): the page asks for a name only; the gateway chooses everything else and checks the name.
export const ADD_ERRORS = ["name_bad", "name_taken", "too_many", "add_failed", "add_unavailable"];

// Whether 添加 can be pressed: something besides white space was typed.
export function nameUsable(text) {
  return typeof text === "string" && text.trim() !== "";
}

// The line under the form after a refusal: the page's own words for a known `code`, else `fallback(error)`, the
// server's message.
export function addErrorText(error, t, fallback) {
  const code = error && error.body && typeof error.body.code === "string" ? error.body.code : "";
  return ADD_ERRORS.includes(code) ? t(`selector.add.error.${code}`) : fallback(error);
}
