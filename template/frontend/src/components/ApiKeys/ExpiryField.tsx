// Keelstone: the expiry of a key, at creation and at rotation. Presets in days, a custom date and,
// only where the organization sets no maximum age, no expiry; a rotation also offers the same
// duration as before (the default, renewed_expires_at computed by the API). The field states the
// resulting expiry and the limit in force. The choices and bounds come from the key policy.
import type { ApiKeyPolicy } from "@/client"
import PresetOrCustom from "@/components/Common/PresetOrCustom"
import { t } from "@/i18n"
import { formatDate, formatDateTime, formatDays } from "@/lib/dates"
import {
  allowsNoExpiry,
  CUSTOM,
  dateInputValue,
  type ExpiryProblem,
  expiryPresets,
  lastCustomDay,
  latestExpiry,
  NONE,
  RENEW,
  resolveExpiry,
} from "@/lib/periods"

interface ExpiryFieldProps {
  id: string
  policy: ApiKeyPolicy
  choice: string
  onChoice: (choice: string) => void
  customDate: string
  onCustomDate: (value: string) => void
  /** At rotation: when the replacement expires with the same duration (null: it does not). */
  renewal?: { expiresAt: string | null }
  /** The time the choice is resolved against (milliseconds). */
  now: number
  disabled?: boolean
}

const problemText = (problem: ExpiryProblem, lastDay: Date): string => {
  if (problem === "past") return t("Choose today or a later day.")
  if (problem === "beyond")
    return t("Choose a day no later than {{date}}.", {
      date: formatDate(lastDay),
    })
  return t("Enter a date.")
}

const resultText = (expiresAt: string | null): string =>
  expiresAt
    ? t("The key expires on {{date}}.", { date: formatDateTime(expiresAt) })
    : t("The key does not expire.")

const ExpiryField = ({
  id,
  policy,
  choice,
  onChoice,
  customDate,
  onCustomDate,
  renewal,
  now,
  disabled,
}: ExpiryFieldProps) => {
  const latest = latestExpiry(policy, now)
  const lastDay = lastCustomDay(policy, now)
  const resolved = resolveExpiry(choice, customDate, policy, now)
  const options = [
    ...(renewal ? [{ value: RENEW, label: t("Same duration as before") }] : []),
    ...expiryPresets(policy).map((days) => ({
      value: String(days),
      label: formatDays(days),
    })),
    ...(allowsNoExpiry(policy) ? [{ value: NONE, label: t("No expiry") }] : []),
  ]
  let result: string | null = null
  if ("renew" in resolved && resolved.renew)
    result = resultText(renewal?.expiresAt ?? null)
  else if ("expiresAt" in resolved && resolved.expiresAt && choice === CUSTOM)
    // A custom date means valid through that day: the key expires at its end.
    result = t("The key is valid through {{date}}.", {
      date: formatDate(resolved.expiresAt),
    })
  else if ("expiresAt" in resolved)
    result = resultText(resolved.expiresAt?.toISOString() ?? null)
  return (
    <PresetOrCustom
      id={id}
      label={t("Expiry")}
      value={choice}
      options={options}
      onChange={onChoice}
      customLabel={t("Custom date")}
      customValue={customDate}
      onCustomChange={onCustomDate}
      input={{
        kind: "date",
        min: dateInputValue(new Date(now)),
        max: dateInputValue(lastDay),
      }}
      error={
        "problem" in resolved ? problemText(resolved.problem, lastDay) : null
      }
      hint={
        <>
          {result}{" "}
          {policy.max_age_days
            ? t(
                "The maximum key age of this organization is {{age}}: a key expires by {{date}} at the latest.",
                {
                  age: formatDays(policy.max_age_days),
                  date: formatDateTime(latest.toISOString()),
                },
              )
            : null}
        </>
      }
      disabled={disabled}
    />
  )
}

export default ExpiryField
