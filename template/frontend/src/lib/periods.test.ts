// Keelstone: unit tests of periods chosen from presets or as a custom value (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { DAY_MS } from "./durations.ts"
import {
  allowsNoExpiry,
  boundedInteger,
  CUSTOM,
  dateInputValue,
  defaultExpiryChoice,
  expiryPresets,
  latestExpiry,
  maxAgeChoice,
  maxGraceHours,
  NONE,
  parseDateInput,
  RENEW,
  resolveExpiry,
  resolveGrace,
  resolveMaxAge,
} from "./periods.ts"

const now = new Date(2026, 11, 24, 12).getTime()
const policy = {
  max_age_days: null as number | null,
  expiry_days_choices: [7, 30, 60, 90],
  default_expiry_days: 30,
  max_key_lifetime_days: 3650,
  grace_minutes_choices: [0, 60, 1440, 10080],
  max_grace_minutes: 10080,
  max_age_days_choices: [90, 180, 365],
  min_max_age_days: 1,
}
const capped = { ...policy, max_age_days: 45 }

describe("a date input", () => {
  test("names a local day, round trip", () => {
    const day = parseDateInput("2027-01-31")
    assert.ok(day)
    assert.equal(day.getHours(), 0)
    assert.equal(dateInputValue(day), "2027-01-31")
  })
  test("refuses a malformed or impossible day", () => {
    assert.equal(parseDateInput(""), null)
    assert.equal(parseDateInput("31/01/2027"), null)
    assert.equal(parseDateInput("2027-02-30"), null)
  })
})

test("a custom number is a whole number within its bounds", () => {
  assert.equal(boundedInteger("45", 1, 3650), 45)
  assert.equal(boundedInteger(" 7 ", 1, 3650), 7)
  for (const value of ["", "0", "3651", "4.5", "-3", "ten"])
    assert.equal(boundedInteger(value, 1, 3650), null, value)
})

describe("the expiry of a key", () => {
  test("offers the presets within the maximum age, and no expiry only without one", () => {
    assert.deepEqual(expiryPresets(policy), [7, 30, 60, 90])
    assert.deepEqual(expiryPresets(capped), [7, 30])
    assert.equal(allowsNoExpiry(policy), true)
    assert.equal(allowsNoExpiry(capped), false)
  })

  test("starts from the default, else the longest preset allowed, else a custom date", () => {
    assert.equal(defaultExpiryChoice(policy), "30")
    assert.equal(defaultExpiryChoice({ ...policy, max_age_days: 20 }), "7")
    assert.equal(defaultExpiryChoice({ ...policy, max_age_days: 3 }), CUSTOM)
  })

  test("is at most the maximum age, else the longest lifetime", () => {
    assert.equal(latestExpiry(capped, now).getTime(), now + 45 * DAY_MS)
    assert.equal(latestExpiry(policy, now).getTime(), now + 3650 * DAY_MS)
  })

  test("resolves a preset, none, a renewal and a custom date", () => {
    assert.deepEqual(resolveExpiry("30", "", policy, now), {
      expiresAt: new Date(now + 30 * DAY_MS),
    })
    assert.deepEqual(resolveExpiry(NONE, "", policy, now), { expiresAt: null })
    assert.deepEqual(resolveExpiry(RENEW, "", policy, now), { renew: true })
    const tomorrow = dateInputValue(new Date(now + DAY_MS))
    assert.deepEqual(resolveExpiry(CUSTOM, tomorrow, capped, now), {
      expiresAt: parseDateInput(tomorrow),
    })
  })

  test("refuses a custom date that is malformed, not after today or beyond the maximum", () => {
    const today = dateInputValue(new Date(now))
    const beyond = dateInputValue(new Date(now + 46 * DAY_MS))
    const last = dateInputValue(new Date(now + 45 * DAY_MS))
    assert.deepEqual(resolveExpiry(CUSTOM, "", capped, now), {
      problem: "invalid",
    })
    assert.deepEqual(resolveExpiry(CUSTOM, today, capped, now), {
      problem: "past",
    })
    assert.deepEqual(resolveExpiry(CUSTOM, beyond, capped, now), {
      problem: "beyond",
    })
    assert.ok("expiresAt" in resolveExpiry(CUSTOM, last, capped, now))
  })
})

describe("the overlap of a rotation", () => {
  test("is a preset or a custom number of hours within the longest overlap", () => {
    assert.equal(maxGraceHours(policy), 168)
    assert.equal(resolveGrace("1440", "", policy), 1440)
    assert.equal(resolveGrace(CUSTOM, "3", policy), 180)
    assert.equal(resolveGrace(CUSTOM, "168", policy), 10080)
    assert.equal(resolveGrace(CUSTOM, "169", policy), null)
    assert.equal(resolveGrace(CUSTOM, "", policy), null)
  })
})

describe("the maximum key age", () => {
  test("shows a preset, none or a custom value", () => {
    assert.equal(maxAgeChoice(policy), NONE)
    assert.equal(maxAgeChoice({ ...policy, max_age_days: 180 }), "180")
    assert.equal(maxAgeChoice(capped), CUSTOM)
  })

  test("is none, a preset or a custom number of days within the bounds", () => {
    assert.deepEqual(resolveMaxAge(NONE, "", policy), { days: null })
    assert.deepEqual(resolveMaxAge("365", "", policy), { days: 365 })
    assert.deepEqual(resolveMaxAge(CUSTOM, "45", policy), { days: 45 })
    assert.equal(resolveMaxAge(CUSTOM, "0", policy), null)
    assert.equal(resolveMaxAge(CUSTOM, "3651", policy), null)
  })
})
