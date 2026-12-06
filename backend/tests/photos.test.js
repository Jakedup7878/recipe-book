"use strict";

// Runs the pure helpers in frontend/photos.js (sizing, pasted-step splitting, alt text).
// prepare() and upload() need a real browser (canvas, XMLHttpRequest), so they aren't tested here.
// test_frontend.py runs this with `node --test`.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SOURCE = fs.readFileSync(path.join(__dirname, "..", "..", "frontend", "photos.js"), "utf8");

function loadPhotos() {
  const context = {};
  context.window = context;  // photos.js sets window.RecipePhotos
  vm.runInNewContext(SOURCE, context);
  return context.RecipePhotos;
}

test("fitWithin shrinks the long side to the limit and keeps the shape", () => {
  const { fitWithin } = loadPhotos();
  assert.deepEqual({ ...fitWithin(4000, 3000, 1600) }, { width: 1600, height: 1200 });
  assert.deepEqual({ ...fitWithin(3000, 4000, 1600) }, { width: 1200, height: 1600 });
  assert.deepEqual({ ...fitWithin(1000, 1000, 400) }, { width: 400, height: 400 });
});

test("fitWithin never enlarges a small photo", () => {
  const { fitWithin } = loadPhotos();
  assert.deepEqual({ ...fitWithin(800, 600, 1600) }, { width: 800, height: 600 });
  assert.deepEqual({ ...fitWithin(1600, 900, 1600) }, { width: 1600, height: 900 });
});

test("fitWithin rounds and never returns a zero side", () => {
  const { fitWithin } = loadPhotos();
  assert.deepEqual({ ...fitWithin(1001, 333, 400) }, { width: 400, height: 133 });
  assert.deepEqual({ ...fitWithin(10000, 3, 400) }, { width: 400, height: 1 });
});

test("splitPastedSteps splits lines and strips numbering and bullets", () => {
  const { splitPastedSteps } = loadPhotos();
  assert.deepEqual([...splitPastedSteps("1. Mix\n\n2) Bake")], ["Mix", "Bake"]);
  assert.deepEqual([...splitPastedSteps("• Chop\r\n- Stir\n  10. Serve  \n   \n")], ["Chop", "Stir", "Serve"]);
  assert.deepEqual([...splitPastedSteps("Add 2 cups flour")], ["Add 2 cups flour"]);
  assert.deepEqual([...splitPastedSteps("")], []);
});

test("splitPastedSteps keeps decimals and negative numbers that only look like markers", () => {
  const { splitPastedSteps } = loadPhotos();
  assert.deepEqual([...splitPastedSteps("1.5 cups flour")], ["1.5 cups flour"]);
  assert.deepEqual([...splitPastedSteps("-5°C overnight\n2. Bake")], ["-5°C overnight", "Bake"]);
});

test("stepAlt numbers from one and cuts the text to 100 characters", () => {
  const { stepAlt } = loadPhotos();
  assert.equal(stepAlt(0, "Mix well"), "Step 1: Mix well");
  assert.equal(stepAlt(2, "x".repeat(150)), "Step 3: " + "x".repeat(100));
});
