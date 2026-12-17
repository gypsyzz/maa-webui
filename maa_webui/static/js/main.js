// Entry point: load the catalog, config and queue, build the three views and the shared log, start the router.

import {errorText} from "./api.js";
import {initBadge} from "./badge.js";
import {h} from "./dom.js";
import {applyI18n, initI18n, onLangChange, t} from "./i18n.js";
import {LogStore, LogView} from "./log.js";
import {Router, hasSideColumn} from "./router.js";
import {ShotPanel} from "./shot.js";
import {catalog, config, loadCatalog, queue, refreshOptions, runState} from "./store.js";
import {initTimerSwitch} from "./timers.js";
import {FarmView} from "./views/farm.js";
import {NiuzaView} from "./views/niuza.js";
import {SettingsView} from "./views/settings.js";

const TITLES = {farm: "nav.farm", niuza: "nav.niuza", settings: "nav.settings"};
// MAA_WEBUI_NAME of this instance (empty when unset), so several tabs of several instances can be told apart.
const INSTANCE = document.body.dataset.instanceName || "";
const pageTitle = (view) => [t(TITLES[view]), INSTANCE, "MAA WebUI"].filter(Boolean).join(" · ");

function bootError(error) {
  const message = document.getElementById("boot-message");
  if (!message) return;
  message.replaceChildren(h("strong", {text: "MAA WebUI: "}), h("span", {text: errorText(error)}), " ", h("button", {type: "button", class: "btn", text: "Reload", on: {click: () => location.reload()}}));
  message.classList.add("error-text");
}

async function boot() {
  const app = document.getElementById("app");
  const lang = document.body.dataset.lang === "en" ? "en" : "zh";
  try {
    await loadCatalog();
  } catch (error) {
    bootError(error);
    return;
  }
  initI18n(catalog.i18n, lang);
  applyI18n(document);
  try {
    await Promise.all([queue.load(), config.load(), runState.refresh().catch(() => {})]);
  } catch (error) {
    bootError(error);
    return;
  }

  const logStore = new LogStore((run) => runState.setRun(run));
  logStore.onEnabled = () => runState.refresh().catch(() => {});
  // New stock numbers for the stage field after a depot scan or a battle, and new drops from the stage table.
  logStore.onDepot = () => refreshOptions("stages");
  logStore.onStages = () => refreshOptions("stages");
  // The next base plan after a base shift: the new plan_index and rev, without losing unsaved edits.
  logStore.onQueue = () => queue.sync();
  logStore.onSetupHint = () => runState.refresh().catch(() => {});
  let streamLost = false;
  logStore.statusListeners.add((connected) => {
    runState.streamConnected = connected;
    // Catch up on anything missed while the stream was down.
    if (!connected) runState.refresh().catch(() => {});
    if (connected && streamLost) {
      refreshOptions("stages");
      refreshOptions("operators");
      queue.sync();
    }
    streamLost = !connected;
  });
  // An update may have brought a new resource, and with it new operators for the 干员培养 list.
  runState.on("run", (run, previous) => {
    if (previous.kind === "update" && previous.state !== "idle" && run.state === "idle") refreshOptions("operators");
  });
  const mainLog = new LogView(logStore);
  const shot = new ShotPanel();
  const side = h("aside", {class: "side"}, mainLog.el, shot.el);

  const farm = new FarmView();
  const niuza = new NiuzaView();
  const settings = new SettingsView(logStore);
  const views = {farm, niuza, settings};

  app.replaceChildren(farm.el, niuza.el, settings.el, side);
  initBadge(document.getElementById("run-badge"));
  initTimerSwitch(document.getElementById("timer-switch"));

  const router = new Router(document.getElementById("tabs"), (view, previous) => {
    if (previous && hasSideColumn(previous)) mainLog.saveScroll();
    app.dataset.view = view;
    for (const [name, instance] of Object.entries(views)) instance.el.classList.toggle("active", name === view);
    if (hasSideColumn(view)) mainLog.restoreScroll();
    shot.setActive(hasSideColumn(view));
    if (views[view].onShow) views[view].onShow();
    document.title = pageTitle(view);
  });
  router.start(document.body.dataset.initialView);
  farm.onOpenSettings = () => {
    router.go("settings");
    settings.showSection("connection");
  };
  onLangChange(() => (document.title = pageTitle(router.current)));

  logStore.connect();
  // next_timer moves on by itself; the run state itself arrives over the event stream.
  setInterval(() => runState.refresh().catch(() => {}), 60000);
  // Send pending edits right away when the page goes away (the requests use keepalive).
  const flushAll = () => {
    if (queue.saver.dirty) queue.flush();
    if (config.saver.dirty) config.flush();
  };
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flushAll();
  });
  window.addEventListener("pagehide", flushAll);
}

boot();
