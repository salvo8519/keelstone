// Keelstone: unit tests of the key of the members of an organization (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { membersQueryKey } from "./membersQuery.ts"

describe("membersQueryKey", () => {
  test("names the organization and the page", () => {
    assert.deepEqual(membersQueryKey("org-a", { skip: 10, limit: 10 }), [
      "organizations",
      "org-a",
      "members",
      { skip: 10, limit: 10 },
    ])
  })

  test("differs between organizations for the same page", () => {
    const page = { skip: 0, limit: 10 }
    assert.notDeepEqual(
      membersQueryKey("org-a", page),
      membersQueryKey("org-b", page),
    )
  })

  test("is invalidated with the members of its organization", () => {
    const prefix = ["organizations", "org-a", "members"]
    const key = membersQueryKey("org-a", { skip: 20, limit: 10 })
    assert.deepEqual(key.slice(0, prefix.length), prefix)
  })
})
