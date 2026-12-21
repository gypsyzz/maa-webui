// Touch input on the screenshot (DESIGN 9.3): coordinate mapping, gestures, and when nothing may be sent.
// Run with: node --test tests/js/

import assert from "node:assert/strict";
import test from "node:test";

import {LONG_PRESS_MS, MAX_AGE_MS, blockReason, gestureAction, leftText, pauseShown, resumeDeadline, runBlocks, toImagePoint} from "../../maa_webui/static/js/touch.js";

const picture = {width: 1280, height: 720};

test("maps a scaled picture to its own pixels", () => {
  const box = {left: 100, top: 50, width: 640, height: 360}; // exactly half size, no bars
  assert.deepEqual(toImagePoint(box, picture, {x: 100, y: 50}), {x: 0, y: 0});
  assert.deepEqual(toImagePoint(box, picture, {x: 420, y: 230}), {x: 640, y: 360});
  assert.deepEqual(toImagePoint(box, picture, {x: 739.9, y: 409.9}), {x: 1279, y: 719});
  assert.equal(toImagePoint(box, picture, {x: 740, y: 200}), null);
});

test("maps a letterboxed picture and ignores the bars", () => {
  // object-fit: contain in a 400x400 box: scaled to 400x225, bars of 87.5 px above and below.
  const box = {left: 0, top: 0, width: 400, height: 400};
  assert.equal(toImagePoint(box, picture, {x: 200, y: 80}), null);
  assert.deepEqual(toImagePoint(box, picture, {x: 0, y: 87.5}), {x: 0, y: 0});
  assert.deepEqual(toImagePoint(box, picture, {x: 200, y: 200}), {x: 640, y: 360});
  assert.equal(toImagePoint(box, picture, {x: 200, y: 313}), null);
  // Bars left and right: a tall box narrower than the picture's shape is wide.
  const wide = {left: 10, top: 0, width: 800, height: 225};
  assert.equal(toImagePoint(wide, picture, {x: 100, y: 100}), null);
  assert.deepEqual(toImagePoint(wide, picture, {x: 410, y: 112.5}), {x: 640, y: 360});
  // The end of a swipe that left the picture is held to its edge.
  assert.deepEqual(toImagePoint(box, picture, {x: 500, y: 20}, true), {x: 1279, y: 0});
  assert.equal(toImagePoint(box, {width: 0, height: 0}, {x: 1, y: 1}), null);
});

test("tap, long press and swipe", () => {
  const start = {x: 100, y: 200};
  assert.deepEqual(gestureAction(start, {x: 102, y: 201}, 3, 120), {action: "tap", x: 100, y: 200});
  assert.deepEqual(gestureAction(start, start, 0, LONG_PRESS_MS + 300), {action: "swipe", x1: 100, y1: 200, x2: 100, y2: 200, duration_ms: 800});
  assert.deepEqual(gestureAction(start, start, 2, 9000), {action: "swipe", x1: 100, y1: 200, x2: 100, y2: 200, duration_ms: 3000});
  assert.deepEqual(gestureAction(start, {x: 600, y: 210}, 250, 333.4), {action: "swipe", x1: 100, y1: 200, x2: 600, y2: 210, duration_ms: 333});
  assert.deepEqual(gestureAction(start, {x: 600, y: 210}, 250, 10), {action: "swipe", x1: 100, y1: 200, x2: 600, y2: 210, duration_ms: 50});
});

test("rules: 仅查看, server switch, running task, old picture", () => {
  const now = 1_000_000;
  const ok = {enabled: true, viewOnly: false, run: {state: "idle", kind: null}, pictureAt: now - 2000, failed: false, now};
  assert.equal(blockReason(ok), null);
  assert.equal(blockReason({...ok, viewOnly: true}), "off");
  assert.equal(blockReason({...ok, viewOnly: true}, false), "off"); // the back key too
  assert.equal(blockReason({...ok, enabled: false}), "off");
  for (const kind of ["queue", "task", "niuza"]) {
    for (const state of ["starting", "running", "stopping"]) assert.equal(blockReason({...ok, run: {state, kind}}), "running");
  }
  assert.equal(blockReason({...ok, run: {state: "running", kind: "update"}}), null);
  assert.equal(blockReason({...ok, pictureAt: now - MAX_AGE_MS - 1}), "stale");
  assert.equal(blockReason({...ok, pictureAt: 0}), "stale");
  assert.equal(blockReason({...ok, failed: true}), "stale");
  assert.equal(blockReason({...ok, failed: true}, false), null); // the back key needs no picture
  assert.equal(blockReason({...ok, failed: true, run: {state: "running", kind: "task"}}), "running");
  assert.equal(runBlocks(null), false);
  assert.equal(runBlocks({state: "idle", kind: "task"}), false);
});

test("a paused run does not block clicks (DESIGN 9.8)", () => {
  const now = 1_000_000;
  const paused = {state: "running", kind: "queue", paused: true, resume_in: 120};
  assert.equal(runBlocks(paused), false);
  assert.equal(runBlocks({...paused, paused: false}), true);
  const ok = {enabled: true, viewOnly: false, run: paused, pictureAt: now - 2000, failed: false, now};
  assert.equal(blockReason(ok), null); // taps and swipes as when idle
  assert.equal(blockReason({...ok, pictureAt: now - MAX_AGE_MS - 1}), "stale"); // never on an old picture
  assert.equal(blockReason({...ok, viewOnly: true}), "off"); // 仅查看 still wins
  assert.equal(blockReason({...ok, enabled: false}), "off");
  assert.equal(blockReason({...ok, run: {...paused, paused: false}}), "running");
});

test("the pause button: when it shows, and its countdown", () => {
  for (const kind of ["queue", "task", "niuza"]) {
    assert.equal(pauseShown({state: "running", kind, paused: false}), true);
    assert.equal(pauseShown({state: "running", kind, paused: true, resume_in: 3}), true);
    for (const state of ["idle", "starting", "stopping"]) assert.equal(pauseShown({state, kind, paused: false}), false);
  }
  assert.equal(pauseShown({state: "running", kind: "update", paused: false}), false);
  assert.equal(pauseShown(null), false);

  // The deadline is on the page's own clock: the server's time of day plays no part.
  assert.equal(resumeDeadline({state: "running", paused: true, resume_in: 272.4, resume_at: "1999-01-01T00:00:00+00:00"}, 5000), 5000 + 272400);
  assert.equal(resumeDeadline({state: "running", paused: true, resume_in: -1}, 5000), 5000);
  assert.equal(resumeDeadline({state: "running", paused: false, resume_in: null}, 5000), null);
  assert.equal(resumeDeadline({state: "running", paused: true, resume_in: null}, 5000), null);
  assert.equal(resumeDeadline({state: "running", paused: true, resume_in: Number.NaN}, 5000), null);
  assert.equal(resumeDeadline({state: "running"}, 5000), null);
  assert.equal(resumeDeadline(null, 5000), null);

  assert.equal(leftText(300_000, 0), "5:00");
  assert.equal(leftText(272_400, 0), "4:33"); // whole seconds rounded up
  assert.equal(leftText(272_000, 0), "4:32");
  assert.equal(leftText(10_000, 1), "0:10");
  assert.equal(leftText(59_001, 0), "1:00");
  assert.equal(leftText(500, 0), "0:01");
  assert.equal(leftText(0, 0), "0:00");
  assert.equal(leftText(0, 4000), "0:00"); // past the deadline: 0:00 until the server's state event
});
