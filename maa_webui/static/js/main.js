// Entry point: load the catalog, config and queue, build the four views and the shared log, start the router.

import {errorText} from "./api.js";
import {initBadge} from "./badge.js";
import {h} from "./dom.js";
import {applyI18n, initI18n, onLangChange, t} from "./i18n.js";
import {LogStore, LogView} from "./log.js";
import {Router, hasSideColumn} from "./router.js";
import {goneTypes} from "./shared.js";
import {ShotPanel} from "./shot.js";
import {catalog, config, loadAbout, loadCatalog, queue, refreshInfo, refreshOptions, runState, setInfo} from "./store.js";
import {initTimerSwitch} from "./timers.js";
import {UPDATE_HASH, initUpdateLabel} from "./updatelabel.js";
import {FarmView} from "./views/farm.js";
import {NiuzaView} from "./views/niuza.js";
import {SettingsView} from "./views/settings.js";
import {needsReload} from "./webui.js";

const TITLES = {farm: "nav.farm", battle: "nav.battle", niuza: "nav.niuza", settings: "nav.settings"};
// MAA_WEBUI_NAME of this instance (empty when unset), so several tabs of several instances can be told apart.
const INSTANCE = document.body.dataset.instanceName || "";
const pageTitle = (view) => [t(TITLES[view]), INSTANCE, "MAA WebUI"].filter(Boolean).join(" · ");
// The web UI's version this page was served with: once the server runs another (after an update, DESIGN 13), the page
// loads again, so that its scripts are the server's.
const PAGE_VERSION = document.body.dataset.version || "";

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
    await Promise.all([queue.load(), config.load(), runState.refresh().catch(() => {}), loadAbout()]);
  } catch (error) {
    bootError(error);
    return;
  }

  // Send pending edits right away when the page goes away (the requests use keepalive).
  const flushAll = () => {
    if (queue.saver.dirty) queue.flush();
    if (config.saver.dirty) config.flush();
  };
  const logStore = new LogStore((run) => runState.setRun(run));
  logStore.onEnabled = () => runState.refresh().catch(() => {});
  // New stock numbers for the stage field after a depot scan or a battle, and new drops from the stage table.
  logStore.onDepot = () => refreshOptions("stages");
  logStore.onStages = () => refreshOptions("stages");
  // The next base plan after a base shift: the new plan_index and rev, without losing unsaved edits.
  logStore.onQueue = () => queue.sync();
  // The recruitment permits a Recruit task has read, for the open Recruit form.
  logStore.onPermits = (doc) => {
    if (doc && typeof doc === "object") setInfo("permits", doc);
  };
  logStore.onSetupHint = () => runState.refresh().catch(() => {});
  let streamLost = false;
  logStore.statusListeners.add((connected) => {
    runState.streamConnected = connected;
    // Catch up on anything missed while the stream was down; after a restart that is also the server's version.
    if (!connected) runState.refresh().catch(() => {});
    if (connected && streamLost) {
      runState.refresh().catch(() => {});
      refreshOptions("stages");
      refreshOptions("operators");
      refreshOptions("items");
      refreshInfo("permits");
      queue.sync();
    }
    streamLost = !connected;
  });
  // An update may have brought a new resource, and with it new operators for the operator lists and new items for 指定材料.
  runState.on("run", (run, previous) => {
    if (previous.kind === "update" && previous.state !== "idle" && run.state === "idle") {
      refreshOptions("operators");
      refreshOptions("items");
    }
  });
  const mainLog = new LogView(logStore);
  const shot = new ShotPanel();
  const side = h("aside", {class: "side"}, mainLog.el, shot.el);

  const farm = new FarmView();
  // 自动战斗 and 牛杂: one view, the entries of its own page (DESIGN 6.2).
  const battle = new NiuzaView("battle");
  const niuza = new NiuzaView("niuza");
  const settings = new SettingsView(logStore);
  const views = {farm, battle, niuza, settings};
  // The list's last task that 自动战斗 shares has gone: the server keeps its settings with the entry (DESIGN 7.4).
  queue.on("base", (before, after) => {
    if (goneTypes(before, after, catalog.minigames.entries).length) config.pickUp().catch(() => {});
  });
  // The label of the top row, the versions of 软件更新 and its WebUI part follow the server (DESIGN 10, 13).
  logStore.onWebui = () => {
    runState.refresh().catch(() => {});
    settings.onWebuiChanged();
  };
  logStore.onVersions = () => settings.onVersionsChanged();

  app.replaceChildren(farm.el, battle.el, niuza.el, settings.el, side);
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
  const openUpdates = () => {
    router.go("settings");
    settings.showUpdate();
  };
  initUpdateLabel(document.getElementById("update-label"), openUpdates);
  // /settings#update (the label's link, or this page loading again after an update): 软件更新, then the plain address.
  if (location.hash === UPDATE_HASH) {
    history.replaceState(history.state, "", location.pathname + location.search);
    if (router.current === "settings") settings.showUpdate();
  }
  let reloading = false;
  const followServer = (version) => {
    if (reloading || !needsReload(PAGE_VERSION, version)) return;
    reloading = true;
    flushAll();
    if (router.current === "settings") history.replaceState(history.state, "", location.pathname + location.search + UPDATE_HASH);
    location.reload();
  };
  runState.on("state", (doc) => followServer(doc && doc.version));
  settings.onServerVersion = followServer;
  followServer(runState.version);
  onLangChange(() => (document.title = pageTitle(router.current)));

  logStore.connect();
  // next_timer moves on by itself; the run state itself arrives over the event stream.
  setInterval(() => runState.refresh().catch(() => {}), 60000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flushAll();
  });
  window.addEventListener("pagehide", flushAll);
}

boot();
