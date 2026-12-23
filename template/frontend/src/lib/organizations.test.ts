// Keelstone: unit tests of the organization the screens show (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import {
  administersOrganization,
  managesMember,
  organizationName,
  resolveActiveOrganization,
  shouldAdopt,
} from "./organizations.ts"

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

  test("is stored only for a signed-in user without a choice, read when written", () => {
    assert.equal(shouldAdopt("t", true, null), true)
    assert.equal(shouldAdopt(null, true, null), false, "nothing to store")
    assert.equal(shouldAdopt("t", false, null), false, "signed out meanwhile")
    assert.equal(shouldAdopt("t", true, "chosen"), false, "a choice stands")
  })
})

describe("administersOrganization", () => {
  test("holds for owners and administrators only", () => {
    assert.deepEqual(
      ["owner", "admin", "member", "viewer", undefined].map(
        administersOrganization,
      ),
      [true, true, false, false, false],
    )
  })
})

describe("managesMember", () => {
  const roles = ["owner", "admin", "member", "viewer"]

  test("an owner manages every member, owners included", () => {
    assert.deepEqual(
      roles.map((target) => managesMember("owner", target)),
      [true, true, true, true],
    )
  })

  test("an administrator manages members and viewers only", () => {
    assert.deepEqual(
      roles.map((target) => managesMember("admin", target)),
      [false, false, true, true],
    )
  })

  test("members and viewers manage nobody", () => {
    for (const actor of ["member", "viewer"])
      assert.deepEqual(
        roles.map((target) => managesMember(actor, target)),
        [false, false, false, false],
      )
  })
})
