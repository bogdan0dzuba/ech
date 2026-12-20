import test from "node:test";
import assert from "node:assert/strict";
import { scenarios } from "./scenarios.mjs";
import { duration, partition } from "./shards.mjs";
import { timings } from "./timings.mjs";

test("каждый замер относится к существующему сценарию", () => {
  assert.deepEqual(Object.keys(timings).sort(), Object.keys(scenarios).sort());
  for (const value of Object.values(timings)) {
    for (const device of ["desktop", "iphone13"]) assert.ok(value[device] > 0);
  }
  assert.equal(duration("newScenario"), 5000);
});

test("части покрывают все сценарии ровно один раз", () => {
  const entries = Object.entries(scenarios);
  for (const device of [undefined, "desktop", "iphone13"]) {
    for (const n of [1, 2, 4, entries.length]) {
      const parts = partition(entries, n, device);
      assert.deepEqual(parts.flat().map(([name]) => name).sort(), Object.keys(scenarios).sort());
      assert.deepEqual(parts, partition(entries, n, device));
      assert.ok(parts.every((part) => part.length));
    }
  }
  assert.throws(() => partition(entries, 0));
  assert.throws(() => partition(entries, entries.length + 1));
});
