// Keelstone: periods chosen from presets or as a custom value (the expiry of a key, the overlap
// of a rotation, the maximum age of keys), one rule for every screen that offers one. The presets
// and the bounds come from the API (GET /api-keys/policy); this module holds no duration.
import { DAY_MS, MINUTES } from "@/lib/durations"

/** The choice of a custom value, next to the presets. */
export const CUSTOM = "custom"
/** The choice of no expiry, or of no maximum. */
export const NONE = "none"
/** The choice of a rotation that keeps the duration of the key it replaces. */
export const RENEW = "renew"

const pad = (value: number): string => String(value).padStart(2, "0")

/** The value of a date input for `moment`, in the local calendar (YYYY-MM-DD). */
export const dateInputValue = (moment: Date): string =>
  `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())}`

/**
 * The start of the local day a date input names, or null for a malformed value. A local day,
 * not a UTC one: the day a person picks never turns into the day before in their time zone.
 */
export const parseDateInput = (value: string): Date | null => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return null
  const [year, month, day] = match.slice(1).map(Number)
  const moment = new Date(year, month - 1, day)
  return moment.getMonth() === month - 1 && moment.getDate() === day
    ? moment
    : null
}

export const addDays = (now: number, days: number): Date =>
  new Date(now + days * DAY_MS)

/** The last moment of the local day of `moment`: a key valid through a day expires then. */
export const endOfDay = (moment: Date): Date =>
  new Date(
    moment.getFullYear(),
    moment.getMonth(),
    moment.getDate(),
    23,
    59,
    59,
    999,
  )

/** A whole number written in a custom field, within `min` and `max`; otherwise null. */
export const boundedInteger = (
  value: string,
  min: number,
  max: number,
): number | null => {
  if (!/^\d+$/.test(value.trim())) return null
  const number = Number(value)
  return number >= min && number <= max ? number : null
}

/** What the API needs to state an expiry: the presets, the bounds and the organization's maximum. */
export interface ExpiryPolicy {
  max_age_days?: number | null
  expiry_days_choices: number[]
  default_expiry_days: number
  max_key_lifetime_days: number
}

/**
 * The latest expiry a key issued at `now` may have: the maximum age, else the longest lifetime. A
 * maximum out of the bounds counts as the longest lifetime, as in the API (`capped_expiry`).
 */
export const latestExpiry = (policy: ExpiryPolicy, now: number): Date =>
  addDays(
    now,
    Math.min(
      policy.max_age_days ?? policy.max_key_lifetime_days,
      policy.max_key_lifetime_days,
    ),
  )

/** The last day a custom expiry may name: the key stays valid through it, within `latestExpiry`. */
export const lastCustomDay = (policy: ExpiryPolicy, now: number): Date => {
  const latest = latestExpiry(policy, now)
  if (endOfDay(latest).getTime() <= latest.getTime()) return latest
  // The previous calendar day, not 24 hours earlier: a change of daylight saving time makes a
  // day 23 or 25 hours long.
  return new Date(latest.getFullYear(), latest.getMonth(), latest.getDate() - 1)
}

/** The expiry presets the organization allows: those within its maximum age. */
export const expiryPresets = (policy: ExpiryPolicy): number[] =>
  policy.expiry_days_choices.filter(
    (days) => !policy.max_age_days || days <= policy.max_age_days,
  )

/** Whether a key may be issued without expiry: only where the organization sets no maximum. */
export const allowsNoExpiry = (policy: ExpiryPolicy): boolean =>
  !policy.max_age_days

/** The first expiry choice of a new key: the default preset, else the longest allowed, else custom. */
export const defaultExpiryChoice = (policy: ExpiryPolicy): string => {
  const presets = expiryPresets(policy)
  if (presets.includes(policy.default_expiry_days))
    return String(policy.default_expiry_days)
  return presets.length ? String(Math.max(...presets)) : CUSTOM
}

export type ExpiryProblem = "invalid" | "past" | "beyond"

export type ResolvedExpiry =
  | { expiresAt: Date | null; renew?: false }
  | { renew: true }
  | { problem: ExpiryProblem }

/**
 * The expiry of a choice made at `now`: a preset in days, a custom date, none, or a renewal. A
 * custom date means valid through that day: the key expires at the end of the local day, which
 * must lie in the future and no later than `latestExpiry`, the rule the API applies.
 */
export const resolveExpiry = (
  choice: string,
  customDate: string,
  policy: ExpiryPolicy,
  now: number,
): ResolvedExpiry => {
  if (choice === RENEW) return { renew: true }
  if (choice === NONE) return { expiresAt: null }
  if (choice !== CUSTOM) return { expiresAt: addDays(now, Number(choice)) }
  const day = parseDateInput(customDate)
  if (!day) return { problem: "invalid" }
  const expiresAt = endOfDay(day)
  if (expiresAt.getTime() <= now) return { problem: "past" }
  if (expiresAt.getTime() > latestExpiry(policy, now).getTime())
    return { problem: "beyond" }
  return { expiresAt }
}

/** What the API needs to state an overlap: its presets and its longest value. */
export interface GracePolicy {
  grace_minutes_choices: number[]
  max_grace_minutes: number
}

/** The longest custom overlap in whole hours. */
export const maxGraceHours = (policy: GracePolicy): number =>
  Math.floor(policy.max_grace_minutes / MINUTES.hour)

/** The overlap of a choice in minutes: a preset, or a custom number of hours; null when invalid. */
export const resolveGrace = (
  choice: string,
  customHours: string,
  policy: GracePolicy,
): number | null => {
  if (choice !== CUSTOM) return Number(choice)
  const hours = boundedInteger(customHours, 0, maxGraceHours(policy))
  return hours === null ? null : hours * MINUTES.hour
}

/** What the API needs to state a maximum age: its presets and bounds. */
export interface MaxAgePolicy {
  max_age_days?: number | null
  max_age_days_choices: number[]
  min_max_age_days: number
  max_key_lifetime_days: number
}

/** The choice that shows the maximum in force: none, a preset, or custom. */
export const maxAgeChoice = (policy: MaxAgePolicy): string => {
  if (!policy.max_age_days) return NONE
  return policy.max_age_days_choices.includes(policy.max_age_days)
    ? String(policy.max_age_days)
    : CUSTOM
}

/** The maximum age of a choice: `{ days }` (null for none), or null when the custom value is invalid. */
export const resolveMaxAge = (
  choice: string,
  customDays: string,
  policy: MaxAgePolicy,
): { days: number | null } | null => {
  if (choice === NONE) return { days: null }
  if (choice !== CUSTOM) return { days: Number(choice) }
  const days = boundedInteger(
    customDays,
    policy.min_max_age_days,
    policy.max_key_lifetime_days,
  )
  return days === null ? null : { days }
}
