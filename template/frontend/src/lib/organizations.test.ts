// Keelstone: unit tests of the organization the screens show (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { organizationName, resolveActiveOrganization } from "./organizations.ts"

const personal = { id: "p", name: "Personal", is_personal: true }
const team = { id: "t", name: "Northwind Labs", is_personal: false }
const other = { id: "o", name: "Other", is_personal: false }

describe("the organization the screens show", () => {
  test("is the stored choice, or nothing while the list lacks it", () => {
    assert.deepEqual(resolveActiveOrganization([personal, team], "t"), {
      active: team,
      adopt: null,
    })
    assert.deepEqual(resolveActiveOrganization([personal], "t"), {
      active: undefined,
      adopt: null,
    })
  })

  test("without a choice, is the personal one, where requests without a header go", () => {
    assert.deepEqual(resolveActiveOrganization([team, personal], null), {
      active: personal,
      adopt: null,
    })
  })

  test("without a personal one, is stored first, so screens and requests agree", () => {
    assert.deepEqual(resolveActiveOrganization([team, other], null), {
      active: undefined,
      adopt: "t",
    })
    assert.deepEqual(resolveActiveOrganization([], null), {
      active: undefined,
      adopt: null,
    })
  })

  test("is named for the user, the personal one included", () => {
    assert.equal(organizationName([personal, team], "t"), "Northwind Labs")
    assert.equal(organizationName([personal, team], null), "Personal")
    assert.equal(organizationName([team], "gone"), undefined)
  })
})
