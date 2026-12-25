// Keelstone: dates and times shown in the language of the interface, one rule for every screen.
import { currentLanguage, N_, t } from "@/i18n"
import { type DurationUnit, durationParts, MINUTES } from "@/lib/durations"

export const formatDateTime = (value?: string | null): string =>
  value ? new Date(value).toLocaleString(currentLanguage()) : "-"

/** A day of the calendar, without the time. */
export const formatDate = (value: Date): string =>
  value.toLocaleDateString(currentLanguage())

const ONE: Record<DurationUnit, string> = {
  minute: N_("1 minute"),
  hour: N_("1 hour"),
  day: N_("1 day"),
}

/** A duration in minutes as words, in the largest unit that divides it ("24 hours", "7 days"). */
export const formatDuration = (minutes: number): string => {
  const { count, unit } = durationParts(minutes)
  if (count === 1) return t(ONE[unit])
  if (unit === "day") return t("{{count}} days", { count })
  if (unit === "hour") return t("{{count}} hours", { count })
  return t("{{count}} minutes", { count })
}

/** An age in whole days as words. */
export const formatDays = (days: number): string =>
  days < 1 ? t("Less than a day") : formatDuration(days * MINUTES.day)
