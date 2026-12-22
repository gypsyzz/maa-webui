// Client-side state: catalog, queue, config, run state. Edits change the local model at once and are saved
// automatically (debounced) with the document's `rev`. Saves run one at a time; edits made while a save is in
// flight are kept and go out with the next save, so a slow save never overwrites newer edits. A 409 reloads the
// document from the server and tells the user the change was not applied, unless the server has only moved a base plan
// on (DESIGN 9.6): then the page takes that and sends its edits again.

import {errorText, get, post, put} from "./api.js";
import {t} from "./i18n.js";
import {clone, jsonEqual} from "./paths.js";
import {applyPlanIndex, planIndexChanges} from "./rebase.js";
import {mergeConfig} from "./schema.js";
import {setSaveState, toast} from "./ui.js";

class Emitter {
  constructor() {
    this.listeners = new Map();
  }

  on(event, listener) {
    if (!this.listeners.has(event)) this.listeners.set(event, new Set());
    this.listeners.get(event).add(listener);
    return () => this.listeners.get(event).delete(listener);
  }

  emit(event, ...args) {
    for (const listener of this.listeners.get(event) || []) {
      try {
        listener(...args);
      } catch (error) {
        console.error(error);
      }
    }
  }
}

const RETRY_MS = 5000;

// Serializes saves of one document. `step()` performs one save and returns true on success.
class Saver {
  constructor(name, step, delay = 450) {
    this.name = name;
    this.step = step;
    this.delay = delay;
    this.dirty = false;
    this.timer = null;
    this.chain = Promise.resolve(true);
    this.failedOnce = false;
  }

  touch() {
    this.dirty = true;
    setSaveState(this.name, "pending");
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush(), this.delay);
  }

  retryLater() {
    this.dirty = true;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush(), RETRY_MS);
  }

  async saveStep() {
    if (!this.dirty) return true;
    this.dirty = false;
    setSaveState(this.name, "saving");
    let ok = false;
    try {
      ok = await this.step();
    } catch (error) {
      console.error(error);
      ok = false;
    }
    if (this.dirty && ok) setSaveState(this.name, "pending");
    else setSaveState(this.name, ok ? "saved" : "failed");
    return ok;
  }

  // Save now (after any save in flight). Resolves true when nothing is left unsaved.
  flush() {
    clearTimeout(this.timer);
    this.timer = null;
    this.chain = this.chain.then(() => this.saveStep(), () => this.saveStep());
    return this.chain;
  }

  // Save, then run `fn` with no other save of this document in between.
  exclusive(fn) {
    clearTimeout(this.timer);
    this.timer = null;
    const run = this.chain.then(async () => {
      const ok = await this.saveStep();
      return fn(ok);
    });
    this.chain = run.then(() => true, () => true);
    return run;
  }

  networkFailure(error) {
    this.retryLater();
    if (!this.failedOnce) toast(`${t("msg.save_failed")}: ${errorText(error)}`, "error");
    this.failedOnce = true;
  }
}

// Catalog ----------------------------------------------------------------------------------------------------------

export const catalog = {tasks: {}, order: [], minigames: {categories: [], event_shop_presets: [], entries: []}, i18n: {zh: {}, en: {}}, cli_types: [], problems: []};

export async function loadCatalog() {
  Object.assign(catalog, await get("/api/catalog"));
  return catalog;
}

export function taskSchema(type) {
  return catalog.tasks[type] || null;
}

const optionCache = new Map(); // source -> {time, promise}
// `stale` (source): a cached source was dropped; forms showing it fetch it again.
export const optionEvents = new Emitter();
// Sources that change with the clock are fetched again when a form asks for them after this many ms. `stages`: what
// is open changes at 04:00 server time and when an event starts or ends (and it is dropped when client_type changes).
const OPTION_MAX_AGE = {stages: 5 * 60 * 1000};

// Dynamic option sources (`options_from`): the whole response, shared by the page.
export function optionsDoc(source) {
  const cached = optionCache.get(source);
  const maxAge = OPTION_MAX_AGE[source];
  if (cached && !(maxAge && Date.now() - cached.time > maxAge)) return cached.promise;
  const entry = {time: Date.now(), promise: null};
  entry.promise = get(`/api/options/${encodeURIComponent(source)}`)
    .then((doc) => (doc && typeof doc === "object" ? doc : {}))
    .catch((error) => {
      if (optionCache.get(source) === entry) optionCache.delete(source);
      console.warn(`options ${source}: ${errorText(error)}`);
      return {};
    });
  optionCache.set(source, entry);
  return entry.promise;
}

export function optionsFrom(source) {
  return optionsDoc(source).then((doc) => (Array.isArray(doc.options) ? doc.options : []));
}

// Drop a cached source, so that the forms showing it fetch it again: `stages` after the client type was saved, when the
// depot stock has changed (an event on the log stream, DESIGN 9.4) and when the stage table's drops have arrived (6.4),
// `operators` after an update run (main.js).
export function refreshOptions(source) {
  optionCache.delete(source);
  optionEvents.emit("stale", source);
}

// Pieces of information that task forms show (a schema's `info`, DESIGN 6.1): GET /api/info/<name>, fetched when a form
// first shows one, set from the event stream when it changes (`permits`, 9.7) and fetched again after the stream has
// reconnected. `change` (name, doc) tells the open forms.
const infoCache = new Map(); // name -> promise of the doc
export const infoEvents = new Emitter();

export function infoDoc(name) {
  if (!infoCache.has(name)) {
    const promise = get(`/api/info/${encodeURIComponent(name)}`).catch((error) => {
      if (infoCache.get(name) === promise) infoCache.delete(name);
      console.warn(`info ${name}: ${errorText(error)}`);
      return null;
    });
    infoCache.set(name, promise);
  }
  return infoCache.get(name);
}

export function setInfo(name, doc) {
  infoCache.set(name, Promise.resolve(doc));
  infoEvents.emit("change", name, doc);
}

// Fetch again what a form has asked for before (after the event stream has reconnected).
export function refreshInfo(name) {
  if (!infoCache.has(name)) return;
  infoCache.delete(name);
  infoDoc(name).then((doc) => {
    if (doc) infoEvents.emit("change", name, doc);
  });
}

// The links of 设置 → 关于 and of 软件更新 (GET /api/about, DESIGN 11), loaded once with the page; none when that fails.
export const about = {version: "", project: [], maa: [], changelog: {}};

export async function loadAbout() {
  try {
    Object.assign(about, await get("/api/about"));
  } catch (error) {
    console.warn(`about: ${errorText(error)}`);
  }
}

// Queue --------------------------------------------------------------------------------------------------------------

class QueueStore extends Emitter {
  constructor() {
    super();
    this.tasks = [];
    this.rev = "";
    // The server's tasks at `rev`, which the page's unsaved edits are made on (rebase.js).
    this.base = [];
    this.saver = new Saver("queue", () => this.save());
  }

  set(doc) {
    const before = this.base;
    this.tasks = Array.isArray(doc.tasks) ? doc.tasks : [];
    this.rev = doc.rev || "";
    this.base = clone(this.tasks);
    this.emit("base", before, this.base);
  }

  async load() {
    this.set(await get("/api/queue"));
    this.emit("reload");
  }

  find(id) {
    return this.tasks.find((task) => task.id === id) || null;
  }

  // Call after changing this.tasks in place.
  changed() {
    this.saver.touch();
    this.emit("change");
  }

  flush() {
    return this.saver.flush();
  }

  async save() {
    for (let attempt = 0; ; attempt++) {
      const snapshot = clone(this.tasks);
      try {
        const doc = await put("/api/queue", {tasks: snapshot, rev: this.rev});
        const before = this.base;
        this.rev = doc.rev;
        this.base = clone(doc.tasks);
        // The server's list has changed: 自动战斗 may now keep settings the list held (DESIGN 7.4).
        this.emit("base", before, this.base);
        this.saver.failedOnce = false;
        if (!this.saver.dirty && !jsonEqual(doc.tasks, this.tasks)) {
          this.tasks = doc.tasks;
          this.emit("reload");
        }
        return true;
      } catch (error) {
        if (error.status === 0 || error.status >= 500) {
          this.saver.networkFailure(error);
          return false;
        }
        // The server has moved a base plan on meanwhile: take it and send the edits again.
        if (error.status === 409 && attempt < 2 && (await this.rebase().catch(() => false))) continue;
        toast(error.status === 409 ? t("msg.conflict_reloaded") : `${t("msg.save_failed")}: ${errorText(error)}`, error.status === 409 ? "warn" : "error");
        this.saver.dirty = false;
        await this.load().catch(() => {});
        return false;
      }
    }
  }

  // The server's queue, when it differs from `base` only in plan_index values (DESIGN 9.6): its rev and those values are
  // taken, the page's own edits kept, and `plan_index` names the tasks whose number changed. False when it differs in more.
  async rebase() {
    const doc = await get("/api/queue");
    if (doc.rev === this.rev) return true;
    const changes = planIndexChanges(this.base, this.tasks, doc.tasks);
    if (!changes) return false;
    applyPlanIndex(this.tasks, changes);
    this.rev = doc.rev;
    this.base = clone(doc.tasks);
    if (changes.length) this.emit("plan_index", changes.map((change) => change.id));
    return true;
  }

  // The server has changed the queue itself (`queue` on the event stream, DESIGN 9.6), or the stream was lost for a
  // while: after any save in flight, take its plan_index values and rev, keeping unsaved edits. When it differs in more
  // (another page saved) and nothing is unsaved, take its document.
  sync() {
    return this.saver.exclusive(async () => {
      try {
        if (!(await this.rebase()) && !this.saver.dirty) await this.load();
      } catch (error) {
        console.warn(`queue: ${errorText(error)}`);
      }
    });
  }

  // After the server changed the queue itself (import): take its document.
  replace(doc) {
    this.set(doc);
    this.saver.dirty = false;
    this.emit("reload");
  }
}

export const queue = new QueueStore();

// Config -------------------------------------------------------------------------------------------------------------

class ConfigStore extends Emitter {
  constructor() {
    super();
    this.doc = {};
    this.rev = "";
    this.pending = {};
    this.saver = new Saver("config", () => this.save());
  }

  async load() {
    const doc = await get("/api/config");
    this.doc = doc.config;
    this.rev = doc.rev;
    this.pending = {};
    this.emit("reload");
  }

  // Apply a partial update locally and queue it for saving.
  patch(partial) {
    this.doc = mergeConfig(this.doc, partial);
    this.pending = mergeConfig(this.pending, partial, true);
    this.saver.touch();
    this.emit("change", partial);
  }

  flush() {
    return this.saver.flush();
  }

  async save() {
    const sending = this.pending;
    this.pending = {};
    if (!Object.keys(sending).length) return true;
    try {
      const doc = await put("/api/config", {config: sending, rev: this.rev});
      this.rev = doc.rev;
      this.saver.failedOnce = false;
      const next = mergeConfig(doc.config, this.pending);
      const changed = !jsonEqual(next, this.doc);
      this.doc = next;
      if (changed) this.emit("reload");
      this.emit("saved", sending);
      return true;
    } catch (error) {
      if (error.status === 0 || error.status >= 500) {
        this.pending = mergeConfig(sending, this.pending, true);
        this.saver.networkFailure(error);
        return false;
      }
      // A stale rev is a conflict; any other refusal (also a 409, such as a container change during a run) is shown as it is.
      const conflict = error.status === 409 && (!error.field || error.field === "rev");
      toast(conflict ? t("msg.conflict_reloaded") : `${t("msg.save_failed")}: ${errorText(error)}`, conflict ? "warn" : "error");
      this.saver.dirty = false;
      await this.load().catch(() => {});
      this.emit("failed", error);
      return false;
    }
  }

  // Take the server's current document (after a run changed config.niuza), keeping edits not yet sent.
  async refresh() {
    const doc = await get("/api/config");
    this.rev = doc.rev;
    const next = mergeConfig(doc.config, this.pending);
    if (!jsonEqual(next, this.doc)) {
      this.doc = next;
      this.emit("reload");
    }
  }

  // The server changed the document by itself (the settings an entry keeps when the list's last shared task has gone,
  // DESIGN 7.4): after any save in flight, take its document and rev, keeping edits not yet sent.
  pickUp() {
    const run = this.saver.chain.then(() => this.refresh(), () => this.refresh());
    this.saver.chain = run.then(() => true, () => true);
    return run;
  }

  // Save pending edits, then run `fn` (which may change the config on the server), then pick up the new rev,
  // all before any other config save goes out.
  exclusive(fn) {
    return this.saver.exclusive(async (ok) => {
      try {
        return await fn(ok);
      } finally {
        await this.refresh().catch(() => {});
      }
    });
  }
}

export const config = new ConfigStore();

// The stage suggestions follow the client type (server time zone and event list).
config.on("saved", (sent) => {
  if (sent && Object.prototype.hasOwnProperty.call(sent, "client_type")) refreshOptions("stages");
});

// Run state ------------------------------------------------------------------------------------------------------------

class RunStore extends Emitter {
  constructor() {
    super();
    this.run = {state: "idle", kind: null, label: "", started_at: null, ended_at: null, exit_code: null};
    this.nextTimer = null;
    this.nextUpdate = null;
    this.version = ""; // the web UI's version on the server (DESIGN 13)
    this.webuiLatest = null; // a newer release of the web UI
    this.maaUpdateFailed = false; // the last automatic MAA update failed, and none has succeeded since
    this.lastAutoUpdate = null; // {at, ok, log_seq}
    this.enabled = true; // the timer switch (DESIGN 12.4)
    this.setupHint = false; // the first-visit hint of 一键长草 (DESIGN 11)
    this.container = null; // {configured, available, stop_at} while there is a device container (DESIGN 9.2)
    this.containerAvailable = false; // docker is there to choose one under 设置 → 容器
    this.boot = null;
    this.streamConnected = false;
  }

  get idle() {
    return this.run.state === "idle";
  }

  // The run object of a POST response. While the event stream is connected it already delivers every state
  // change in order, and a response can arrive after a newer event (a stop that ends at once), so it is ignored.
  fromResponse(run) {
    if (!this.streamConnected) this.setRun(run);
  }

  setRun(run) {
    if (!run || typeof run.state !== "string") return;
    const previous = this.run;
    this.run = run;
    this.emit("run", run, previous);
  }

  async refresh() {
    this.apply(await get("/api/state"));
  }

  // An /api/state document (also the answer of POST /api/enabled).
  apply(doc) {
    if (!doc || typeof doc !== "object") return;
    if (doc.boot) this.boot = doc.boot;
    this.enabled = doc.enabled !== false;
    this.nextTimer = doc.next_timer || null;
    this.nextUpdate = doc.next_update || null;
    if (typeof doc.version === "string") this.version = doc.version;
    this.webuiLatest = typeof doc.webui_latest === "string" ? doc.webui_latest : null;
    this.maaUpdateFailed = doc.maa_update_failed === true;
    this.lastAutoUpdate = doc.last_auto_update && typeof doc.last_auto_update === "object" ? doc.last_auto_update : null;
    // Whether this instance has a device container (chosen under 设置 → 容器, else MAA_WEBUI_CONTAINER), and docker to choose one.
    this.container = doc.container && doc.container.configured ? doc.container : null;
    this.containerAvailable = Boolean(doc.container && doc.container.available);
    // Touch input from the screenshot panel is allowed (MAA_WEBUI_TOUCH=1 on the server).
    this.touch = doc.touch === true;
    this.setupHint = doc.setup_hint === true;
    if (!this.streamConnected) this.setRun(doc.run);
    this.emit("state", doc);
  }

  async stop() {
    try {
      this.fromResponse(await post("/api/stop"));
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  // Dismiss the first-visit hint for good (on the server, so every page and browser follows).
  async dismissSetupHint() {
    this.setupHint = false;
    this.emit("state", {});
    try {
      this.apply(await post("/api/setup-hint", {show: false}));
    } catch (error) {
      toast(errorText(error), "error");
    }
  }
}

export const runState = new RunStore();
