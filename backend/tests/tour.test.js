"use strict";

// Runs the pure parts of frontend/tour.js: the five stops, and how Back and Next move
// through them (stop 2 has three highlights). The bubble and outline need a real browser.
// test_frontend.py runs this with `node --test`.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SOURCE = fs.readFileSync(path.join(__dirname, "..", "..", "frontend", "tour.js"), "utf8");

function loadTour() {
  const context = {};
  context.window = context;  // tour.js sets window.RecipeTour; there is no document here
  vm.runInNewContext(SOURCE, context);
  return context.RecipeTour;
}

// Stops and highlights are 0-based: stop 1 in the bubble's "1 of 5" is index 0.
const at = (pos) => [pos.stop, pos.highlight];

test("there are five stops, each with a title, a page and at least one highlight with text", () => {
  const { STOPS } = loadTour();
  assert.equal(STOPS.length, 5);
  for (const stop of STOPS) {
    assert.ok(stop.title, "title");
    assert.match(stop.hash, /^#\//);
    assert.ok(stop.highlights.length >= 1, stop.title);
    for (const highlight of stop.highlights) {
      assert.ok(highlight.selector && highlight.text, stop.title);
      if (highlight.otherwise) assert.ok(highlight.otherwise.selector && highlight.otherwise.text);
    }
  }
  assert.deepEqual([...STOPS.map((stop) => stop.hash)], ["#/", "#/new", "#/tour-sample", "#/family", "#/appearance"]);
  assert.equal(STOPS[1].highlights.length, 3);
});

test("Next steps through stop 2's highlights before moving on to stop 3", () => {
  const { position } = loadTour();
  assert.deepEqual(at(position(1, 0 + 1)), [1, 1]);
  assert.deepEqual(at(position(1, 1 + 1)), [1, 2]);
  assert.deepEqual(at(position(1, 2 + 1)), [2, 0]);
});

test("Back from stop 3 goes to stop 2's last highlight, and Back from the start stays put", () => {
  const { position } = loadTour();
  assert.deepEqual(at(position(2, 0 - 1)), [1, 2]);
  assert.deepEqual(at(position(1, 0 - 1)), [0, 0]);
  assert.deepEqual(at(position(0, 0 - 1)), [0, 0]);
  assert.equal(position(0, 0).isFirst, true);
  assert.equal(position(1, 1).isFirst, false);
});

test("the count names the stop, and only stop 5 is the last", () => {
  const { position } = loadTour();
  assert.equal(position(1, 0).count, "2 of 5");
  assert.equal(position(1, 2).count, "2 of 5");
  assert.equal(position(4, 0).count, "5 of 5");
  assert.equal(position(4, 0).isLast, true);
  assert.equal(position(3, 0).isLast, false);
  assert.equal(position(1, 2).isLast, false);
  // Next on the last stop stays there (the button says Done instead).
  assert.deepEqual(at(position(4, 1)), [4, 0]);
});

test("stop 4 points at the family cards when there are some, else at the create and join forms", () => {
  const { STOPS, resolveHighlight } = loadTour();
  const [family] = STOPS[3].highlights;
  const withCards = resolveHighlight(family, (selector) => selector === ".family-card");
  const withNone = resolveHighlight(family, () => false);
  assert.equal(withCards.selector, ".family-card");
  assert.match(withCards.text, /Your families/);
  assert.equal(withNone.selector, ".family-forms");
  assert.match(withNone.text, /Start a family or join one/);
  // Highlights with no alternative are used as they are.
  assert.equal(resolveHighlight(STOPS[0].highlights[0], () => false), STOPS[0].highlights[0]);
});

test("the tour isn't running until it's started", () => {
  assert.equal(loadTour().active(), false);
});
