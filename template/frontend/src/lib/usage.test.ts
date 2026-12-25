// Keelstone: unit tests of who a row of usage belongs to (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { budgetState, limitDraft, limitValue, usagePrincipal } from "./usage.ts"

describe("usagePrincipal", () => {
  test("names a member by name and address", () => {
    const row = { user_id: "u1", full_name: "Ada", email: "ada@example.com" }
    assert.deepEqual(usagePrincipal(row), {
      kind: "member",
      label: "Ada (ada@example.com)",
    })
    assert.deepEqual(
      usagePrincipal({ user_id: "u1", email: "a@example.com" }),
      {
        kind: "member",
        label: "a@example.com",
      },
    )
  })

  test("knows a former member by identifier only", () => {
    assert.deepEqual(usagePrincipal({ user_id: "u2" }), {
      kind: "former_member",
      id: "u2",
    })
  })

  test("names an API key, or gives its identifier", () => {
    assert.deepEqual(usagePrincipal({ api_key_id: "k1", api_key_name: "ci" }), {
      kind: "api_key",
      label: "ci",
    })
    assert.deepEqual(usagePrincipal({ api_key_id: "k1" }), {
      kind: "api_key",
      label: "k1",
    })
  })

  test("marks usage whose author was deleted", () => {
    assert.deepEqual(usagePrincipal({}), { kind: "deleted" })
  })
})

describe("budgetState", () => {
  const thresholds = [80, 100]
  test("is within the budget below the first threshold", () => {
    assert.equal(
      budgetState({ threshold_reached: null, warning_thresholds: thresholds }),
      "within",
    )
  })

  test("warns from the first threshold and is exhausted at the last", () => {
    assert.equal(
      budgetState({ threshold_reached: 80, warning_thresholds: thresholds }),
      "warning",
    )
    assert.equal(
      budgetState({ threshold_reached: 100, warning_thresholds: thresholds }),
      "exhausted",
    )
  })
})

describe("limitDraft", () => {
  test("starts from the platform default or the value stored", () => {
    assert.deepEqual(limitDraft(null, 100), {
      draft: { choice: "none", custom: "" },
      heldToCap: false,
    })
    assert.deepEqual(limitDraft(40, 100), {
      draft: { choice: "custom", custom: "40" },
      heldToCap: false,
    })
  })

  test("holds a value stored above a lowered cap to the cap, which saves", () => {
    const { draft, heldToCap } = limitDraft(500, 100)
    assert.equal(heldToCap, true)
    assert.deepEqual(draft, { choice: "custom", custom: "100" })
    assert.equal(limitValue(draft, 1, 100), 100)
  })
})

describe("limitValue", () => {
  test("sends null for the default, the number within bounds, undefined otherwise", () => {
    assert.equal(limitValue({ choice: "none", custom: "" }, 1, 100), null)
    assert.equal(limitValue({ choice: "custom", custom: "7" }, 1, 100), 7)
    assert.equal(
      limitValue({ choice: "custom", custom: "101" }, 1, 100),
      undefined,
    )
    assert.equal(
      limitValue({ choice: "custom", custom: "0" }, 1, 100),
      undefined,
    )
  })
})
