// The web UI's own updates (DESIGN 13) and the label in the top row: the rules, without the DOM, for the page and for
// node --test.

// The label of the top row: a new web UI version first, else a failed automatic MAA update, else nothing.
export function topNotice(state) {
  if (!state || typeof state !== "object") return null;
  if (typeof state.webui_latest === "string" && state.webui_latest) return {kind: "webui", version: state.webui_latest};
  if (state.maa_update_failed === true) return {kind: "maa_failed"};
  return null;
}

// A page loaded from one version must load again, once, when the server runs another (after an update).
export function needsReload(pageVersion, serverVersion) {
  return typeof pageVersion === "string" && typeof serverVersion === "string" && pageVersion !== "" && serverVersion !== "" && pageVersion !== serverVersion;
}

const LIST_RE = /^\s*(?:[-*+]|\d{1,3}[.)])\s+(.*)$/;
const HEADING_RE = /^\s*#{1,6}\s+(.*?)\s*#*\s*$/;

// Release notes are plain text: paragraphs keep their line breaks, lines starting with -, *, + or "1." become list
// items and "# " lines headings. Nothing is ever HTML; the page sets every piece as text.
export function noteBlocks(text) {
  const blocks = [];
  let current = null;
  const flush = () => {
    if (current) blocks.push(current);
    current = null;
  };
  for (const raw of String(text || "").replace(/\r\n?/g, "\n").split("\n")) {
    const line = raw.replace(/\s+$/, "");
    if (!line.trim()) {
      flush();
      continue;
    }
    const heading = line.match(HEADING_RE);
    const item = line.match(LIST_RE);
    if (heading) {
      flush();
      blocks.push({kind: "heading", text: heading[1]});
    } else if (item) {
      if (!current || current.kind !== "list") {
        flush();
        current = {kind: "list", items: []};
      }
      current.items.push(item[1]);
    } else if (current && current.kind === "list" && /^\s{2,}\S/.test(raw)) {
      // An indented line continues the item above.
      current.items[current.items.length - 1] += ` ${line.trim()}`;
    } else {
      if (!current || current.kind !== "text") {
        flush();
        current = {kind: "text", lines: []};
      }
      current.lines.push(line);
    }
  }
  flush();
  return blocks;
}

// "今天 20:07" and the like: which day (today, yesterday or a date) and the time, in the browser's time.
export function whenParts(iso, now = new Date()) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return null;
  const pad = (number) => String(number).padStart(2, "0");
  const dayOf = (value) => `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const day = dayOf(date) === dayOf(now) ? "today" : dayOf(date) === dayOf(yesterday) ? "yesterday" : "date";
  return {day, date: dayOf(date), time: `${pad(date.getHours())}:${pad(date.getMinutes())}`};
}

// Why the update button is off, as an i18n key and its values; null when it may be pressed.
export function blockedText(eligible) {
  if (!eligible || eligible.ok) return null;
  const known = ["no_git", "not_git", "origin", "not_service", "dirty", "unreleased", "mismatch"];
  const reason = known.includes(eligible.reason) ? eligible.reason : "other";
  return {key: `webui.blocked.${reason}`, vars: {tag: eligible.tag || "", count: eligible.count ?? "", found: eligible.found || "", repo: eligible.repo || "", reason: eligible.reason || ""}};
}

// What the last update says: running, done (to the version this page runs), failed (gone back or not), or nothing.
export function updateOutcome(update) {
  if (!update || typeof update !== "object") return {kind: "none"};
  if (update.status === "running") return {kind: "running", to: update.to};
  if (update.status === "done") return {kind: "done", to: update.to, at: update.finished_at};
  if (update.status === "failed") {
    return {kind: update.rolled_back ? "back" : "failed", to: update.to, from: update.from, reason: update.reason || "", problems: Array.isArray(update.rollback_problems) ? update.rollback_problems : [], at: update.finished_at};
  }
  return {kind: "none"};
}

// A link's address in the page's language: one for every language, or {zh, en}.
export function linkUrl(url, lang) {
  if (typeof url === "string") return url;
  if (!url || typeof url !== "object") return "";
  return url[lang] || url.zh || url.en || "";
}

// The steps of an update in their order, each pending, running, done, skipped or failed.
export function stepList(update) {
  const states = ["pending", "running", "done", "skipped", "failed"];
  return (update && Array.isArray(update.steps) ? update.steps : []).filter((step) => step && typeof step.name === "string").map((step) => ({name: step.name, state: states.includes(step.state) ? step.state : "pending"}));
}
