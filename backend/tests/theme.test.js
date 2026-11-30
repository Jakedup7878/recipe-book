"use strict";

// Runs frontend/theme.js against a fake page (document, localStorage, matchMedia) to check
// how it remembers and applies the cookbook style. test_frontend.py runs this with `node --test`.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SOURCE = fs.readFileSync(path.join(__dirname, "..", "..", "frontend", "theme.js"), "utf8");

function loadTheme() {
  const stored = new Map();
  const root = { dataset: {}, style: { removeProperty() {}, setProperty() {} } };
  const context = {
    document: { documentElement: root, querySelector: () => null },
    localStorage: { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, String(v)) },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    navigator: {},
  };
  context.window = context;  // theme.js reads window.matchMedia and sets window.RecipeTheme
  vm.runInNewContext(SOURCE, context);
  return { theme: context.RecipeTheme, root };
}

test("a style that was never chosen shows the book", () => {
  const { theme, root } = loadTheme();
  theme.save({});
  assert.equal(theme.get().style, null);
  assert.equal(root.dataset.style, "book");
});

test("an unknown style is ignored", () => {
  const { theme, root } = loadTheme();
  theme.save({ style: "fancy" });
  assert.equal(theme.get().style, null);
  assert.equal(root.dataset.style, "book");
});

test("each style is applied", () => {
  const { theme, root } = loadTheme();
  assert.deepEqual([...theme.STYLES], ["legacy", "book", "binder", "recipe-box"]);
  for (const style of theme.STYLES) {
    theme.save({ style });
    assert.equal(theme.get().style, style);
    assert.equal(theme.resolvedStyle(), style);
    assert.equal(root.dataset.style, style);
  }
});

test("the note is for members from before the release who haven't chosen a style", () => {
  const { theme } = loadTheme();
  const before = { createdAt: "2026-11-02T10:00:00+00:00", preferences: null };
  assert.equal(theme.needsStyleNote(before), true);
  assert.equal(theme.needsStyleNote({ ...before, preferences: { season: "fall" } }), true);
  assert.equal(theme.needsStyleNote({ ...before, preferences: { style: "binder" } }), false);
  assert.equal(theme.needsStyleNote({ createdAt: "2026-12-05T10:00:00+00:00", preferences: null }), false);
  assert.equal(theme.needsStyleNote(null), false);
});
