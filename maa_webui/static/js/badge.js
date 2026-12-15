// Run-state badge in the top bar: state, what is running, elapsed time. Live on every view.

import {h} from "./dom.js";
import {L, onLangChange, t} from "./i18n.js";
import {catalog, runState} from "./store.js";

function elapsed(startedAt) {
  const start = Date.parse(startedAt);
  if (Number.isNaN(start)) return "";
  let seconds = Math.max(0, Math.floor((Date.now() - start) / 1000));
  const hours = Math.floor(seconds / 3600);
  seconds -= hours * 3600;
  const minutes = Math.floor(seconds / 60);
  seconds -= minutes * 60;
  const pad = (number) => String(number).padStart(2, "0");
  return hours ? `${hours}:${pad(minutes)}:${pad(seconds)}` : `${pad(minutes)}:${pad(seconds)}`;
}

// What is running, in words: the queue's task names, an entry's label, an update target.
function runLabel(run, niuzaEntries) {
  if (!run.kind) return "";
  if (run.kind === "niuza") {
    const entry = (niuzaEntries() || []).find((item) => item.value === run.label) || (catalog.minigames.entries || []).find((item) => item.value === run.label);
    return `${t("kind.niuza")}: ${entry ? L(entry.label, run.label) : run.label}`;
  }
  if (run.kind === "update") return t(`update.${run.label}`);
  return `${t(`kind.${run.kind}`)}: ${run.label}`;
}

export function initBadge(el, niuzaEntries) {
  const dot = h("span", {class: "dot", attrs: {"aria-hidden": "true"}});
  const state = h("span", {class: "badge-state"});
  const label = h("span", {class: "badge-label"});
  const time = h("span", {class: "badge-time"});
  el.replaceChildren(dot, state, label, time);
  let ticker = null;

  const render = () => {
    const run = runState.run;
    el.dataset.state = run.state;
    state.textContent = t(`state.${run.state}`);
    const idle = run.state === "idle";
    const what = idle ? "" : runLabel(run, niuzaEntries);
    label.textContent = what;
    label.hidden = !what;
    label.title = what;
    time.textContent = idle ? "" : elapsed(run.started_at);
    time.hidden = idle;
    const lines = [t(`state.${run.state}`)];
    if (what) lines.push(what);
    if (idle && run.ended_at && run.exit_code !== null && run.exit_code !== undefined) lines.push(t("badge.last_exit", {code: run.exit_code}));
    if (runState.nextTimer) lines.push(t("badge.next_timer", {time: new Date(runState.nextTimer).toLocaleString([], {hour12: false})}));
    el.title = lines.join("\n");
    if (!idle && !ticker) ticker = setInterval(() => (time.textContent = elapsed(runState.run.started_at)), 1000);
    if (idle && ticker) {
      clearInterval(ticker);
      ticker = null;
    }
  };

  runState.on("run", render);
  runState.on("state", render);
  onLangChange(render);
  render();
}
