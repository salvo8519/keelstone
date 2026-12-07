// Keelstone: unit tests of the marked parts of a translated sentence (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { plainValues, slotMarker, splitSlots } from "./slots.ts"

describe("splitSlots", () => {
  test("keeps the text around a slot, in reading order", () => {
    const text = `Righe da 1 a 10 di ${slotMarker("total")}`
    assert.deepEqual(splitSlots(text), [
      { key: "0", text: "Righe da 1 a 10 di " },
      { key: "1", slot: "total" },
    ])
  })

  test("places slots where the translation puts them", () => {
    const text = `${slotMarker("total")} entries, ${slotMarker("page")} shown`
    assert.deepEqual(splitSlots(text), [
      { key: "1", slot: "total" },
      { key: "2", text: " entries, " },
      { key: "3", slot: "page" },
      { key: "4", text: " shown" },
    ])
  })

  test("returns the text alone when it has no slot", () => {
    assert.deepEqual(splitSlots("No results found."), [
      { key: "0", text: "No results found." },
    ])
  })
})

describe("plainValues", () => {
  test("drops the marker from a value, so it cannot open a slot", () => {
    const name = `a${slotMarker("total")}b`
    assert.deepEqual(plainValues({ name, count: 3 }), {
      name: "atotalb",
      count: 3,
    })
    const text = `Members of ${plainValues({ name }).name}`
    assert.deepEqual(splitSlots(text), [
      { key: "0", text: "Members of atotalb" },
    ])
  })
})
