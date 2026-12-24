// Keelstone: unit tests of durations (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { durationParts } from "./durations.ts"

describe("a duration in minutes", () => {
  test("is stated in the largest unit that divides it", () => {
    assert.deepEqual(durationParts(60), { count: 1, unit: "hour" })
    assert.deepEqual(durationParts(1440), { count: 1, unit: "day" })
    assert.deepEqual(durationParts(10080), { count: 7, unit: "day" })
    assert.deepEqual(durationParts(90), { count: 90, unit: "minute" })
    assert.deepEqual(durationParts(0), { count: 0, unit: "minute" })
  })
})
