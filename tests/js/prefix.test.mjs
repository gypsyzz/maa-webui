// Every URL of an instance's page goes through static/js/prefix.js (DESIGN 12.5): /<slug> behind the gateway, nothing on
// the instance's own port. Also the storage key of a setting that belongs to one instance, and a scan of the front end
// for requests that would leave the prefix.

import assert from "node:assert/strict";
import {readdirSync, readFileSync} from "node:fs";
import test from "node:test";

import {PREFIX, at, cleanPrefix, storageKey, within} from "../../maa_webui/static/js/prefix.js";

const JS = new URL("../../maa_webui/static/js/", import.meta.url);

test("only /<slug> is a prefix; anything else in the page counts as none", () => {
  for (const value of ["/second", "/main", "/a", "/0-x_y", `/${"a".repeat(32)}`]) assert.equal(cleanPrefix(value), value);
  for (const value of ["", "/", "second", "/Second", "/second/", "/second/x", "//x", "/-x", `/${"a".repeat(33)}`, '/x"', "/x y", null, undefined, 5]) assert.equal(cleanPrefix(value), "", String(value));
  assert.equal(PREFIX, "", "no document in node: no prefix");
});

test("URLs with and without a prefix", () => {
  assert.equal(at("/api/state", ""), "/api/state");
  assert.equal(at("/api/state", "/second"), "/second/api/state");
  assert.equal(at("/api/log/stream?after=3&boot=x", "/second"), "/second/api/log/stream?after=3&boot=x");
  assert.equal(at("/api/screenshot.png?ts=1", "/main"), "/main/api/screenshot.png?ts=1");
  assert.equal(at("/api/state"), "/api/state", "the page's own prefix by default");
  assert.equal(within("/second/settings", "/second"), "/settings");
  assert.equal(within("/second", "/second"), "/");
  assert.equal(within("/secondary/x", "/second"), "/secondary/x");
  assert.equal(within("/farm", ""), "/farm");
});

test("storage keys: per instance behind the gateway, as before on an instance's own port", () => {
  assert.equal(storageKey("maa-webui.screenshot", ""), "maa-webui.screenshot");
  assert.equal(storageKey("maa-webui.screenshot", "/second"), "maa-webui.screenshot@second");
  assert.notEqual(storageKey("maa-webui.screenshot", "/second"), storageKey("maa-webui.screenshot", "/main"));
});

test("the front end asks for nothing outside the prefix", () => {
  const files = readdirSync(JS, {recursive: true}).filter((name) => name.endsWith(".js"));
  const found = [];
  let requests = 0;
  for (const name of files) {
    const text = readFileSync(new URL(name, JS), "utf-8");
    // Every fetch and EventSource takes its URL from at(); paths for get/put/post go through api.js, which adds it.
    for (const match of text.matchAll(/\b(fetch|new EventSource)\(([^)]*)/g)) {
      requests += 1;
      if (!match[2].startsWith("at(")) found.push(`${name}: ${match[0]}`);
    }
    // Every localStorage key comes from storageKey().
    for (const match of text.matchAll(/localStorage\.(?:getItem|setItem|removeItem)\(([^,)]*)/g)) {
      if (match[1].trim() !== "STORAGE_KEY") found.push(`${name}: ${match[0]}`);
    }
    for (const match of text.matchAll(/const STORAGE_KEY = (.*);/g)) {
      if (!match[1].startsWith("storageKey(")) found.push(`${name}: ${match[0]}`);
    }
    if (/sessionStorage|document\.cookie|indexedDB/.test(text)) found.push(`${name}: other browser storage`);
  }
  assert.deepEqual(found, []);
  assert.equal(requests, 3, "api.js, log.js and shot.js");
});
