// Keelstone: unit tests of the state of an API key (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import {
  ageInDays,
  apiKeyState,
  expiresSoon,
  usableKeysCreatedBy,
} from "./apiKeys.ts"

const now = Date.parse("2026-12-22T12:00:00Z")
const before = "2026-12-22T11:00:00Z"
const after = "2026-12-22T13:00:00Z"

describe("the state of an API key", () => {
  test("follows its revocation and its expiry", () => {
    assert.equal(apiKeyState({}, now), "active")
    assert.equal(apiKeyState({ revoked_at: after }, now), "rotating")
    assert.equal(apiKeyState({ revoked_at: before }, now), "revoked")
    assert.equal(apiKeyState({ expires_at: before }, now), "expired")
    assert.equal(apiKeyState({ expires_at: after }, now), "active")
  })

  test("lists the keys a member created that still authenticate", () => {
    const keys = [
      { id: "mine", created_by_user_id: "u" },
      { id: "rotating", created_by_user_id: "u", revoked_at: after },
      { id: "revoked", created_by_user_id: "u", revoked_at: before },
      { id: "expired", created_by_user_id: "u", expires_at: before },
      { id: "theirs", created_by_user_id: "v" },
      { id: "orphan", created_by_user_id: null },
    ]
    assert.deepEqual(
      usableKeysCreatedBy(keys, "u", now).map((key) => key.id),
      ["mine", "rotating"],
    )
  })

  test("is labelled as expiring soon within the warning days only while it works", () => {
    const inDays = (days: number) =>
      new Date(now + days * 86_400_000).toISOString()
    assert.equal(expiresSoon({ expires_at: inDays(3) }, 7, now), true)
    assert.equal(expiresSoon({ expires_at: inDays(8) }, 7, now), false)
    assert.equal(expiresSoon({}, 7, now), false)
    assert.equal(expiresSoon({ expires_at: before }, 7, now), false)
    assert.equal(
      expiresSoon({ expires_at: inDays(3), revoked_at: before }, 7, now),
      false,
    )
  })

  test("states its age in whole days", () => {
    assert.equal(ageInDays("2026-12-22T11:00:00Z", now), 0)
    assert.equal(ageInDays("2026-12-12T11:00:00Z", now), 10)
    assert.equal(ageInDays("2026-12-23T11:00:00Z", now), 0)
  })
})
