// Pieces of information a task's form shows in one quiet line at its top (a schema's `info`, DESIGN 6.1), from
// GET /api/info/<name>. Pure: no DOM, so tests/js/ can run it under node.

import {t} from "./i18n.js";
import {whenParts} from "./webui.js";

// 招聘许可：1626（今天 04:17） (DESIGN 9.7); "" before the first reading.
export function permitsText(doc, now = new Date()) {
  if (!doc || !Number.isInteger(doc.count) || doc.count < 0) return "";
  const when = whenParts(doc.at, now);
  if (!when) return "";
  return t("info.permits", {count: doc.count, when: t(`when.${when.day}`, {time: when.time, date: when.date})});
}

const TEXTS = {permits: permitsText};

// The line for `name`'s answer; "" for nothing to show or a name this page does not know.
export function infoText(name, doc, now = new Date()) {
  const text = Object.prototype.hasOwnProperty.call(TEXTS, name) ? TEXTS[name] : null;
  return text ? text(doc, now) : "";
}

export function knownInfo(name) {
  return Object.prototype.hasOwnProperty.call(TEXTS, name);
}
