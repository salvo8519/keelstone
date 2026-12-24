// Keelstone: a duration in minutes as a count and the largest unit that divides it exactly, so
// a screen states "24 hours" or "7 days" from the minutes the API sends (src/lib/dates.ts).

export type DurationUnit = "minute" | "hour" | "day"

export interface DurationParts {
  count: number
  unit: DurationUnit
}

export const MINUTES: Record<DurationUnit, number> = {
  minute: 1,
  hour: 60,
  day: 1440,
}

/** One day in milliseconds, for arithmetic on timestamps. */
export const DAY_MS = MINUTES.day * 60 * 1000

export const durationParts = (minutes: number): DurationParts => {
  for (const unit of ["day", "hour"] as const) {
    if (minutes > 0 && minutes % MINUTES[unit] === 0) {
      return { count: minutes / MINUTES[unit], unit }
    }
  }
  return { count: minutes, unit: "minute" }
}
