// Keelstone: unit tests of who a row of usage belongs to (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { budgetState, usagePrincipal } from "./usage.ts"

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
