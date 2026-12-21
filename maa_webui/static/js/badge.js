// Run-state badge in the top bar: state and elapsed time, like the instance selector without the names of the tasks.
// Live on every view.

import {h} from "./dom.js";
import {onLangChange, t} from "./i18n.js";
import {runState} from "./store.js";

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

export function initBadge(el) {
  const dot = h("span", {class: "dot", attrs: {"aria-hidden": "true"}});
  const state = h("span", {class: "badge-state"});
  const time = h("span", {class: "badge-time"});
  el.replaceChildren(dot, state, time);
  let ticker = null;

  const render = () => {
    const run = runState.run;
    // A paused run is still `running` on the server (DESIGN 9.8); the badge says 已暂停.
    const shown = run.paused === true ? "paused" : run.state;
    el.dataset.state = shown;
    state.textContent = t(`state.${shown}`);
    const idle = run.state === "idle";
    time.textContent = idle ? "" : elapsed(run.started_at);
    time.hidden = idle;
    const lines = [t(`state.${shown}`)];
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
