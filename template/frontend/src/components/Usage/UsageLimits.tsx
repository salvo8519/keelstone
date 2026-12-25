// Keelstone (block B, #69): the monthly token budget and the agent turns per person per day of
// the active organization, read and set by its owners and administrators (GET and PUT
// /usage/limits). The budget used this month is shown with its warnings: from 80 percent, and at
// 100 percent new agent turns are refused until the next month or a higher budget. Each limit
// is the platform default or a custom number within the bounds the API gives.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"

import {
  type UsageLimits as Limits,
  type UsageLimitsUpdate,
  UsageService,
} from "@/client"
import PresetOrCustom from "@/components/Common/PresetOrCustom"
import { StatCard } from "@/components/Common/StatCard"
import { StatusLabel, type StatusTone } from "@/components/Common/StatusLabel"
import { Button } from "@/components/ui/button"
import useCustomToast from "@/hooks/useCustomToast"
import { N_, t } from "@/i18n"
import { formatDateTime } from "@/lib/dates"
import { formatCount } from "@/lib/numbers"
import { NONE } from "@/lib/periods"
import { onOrganization, tenantQueryOptions } from "@/lib/session"
import {
  type BudgetState,
  budgetState,
  type LimitDraft,
  limitDraft,
  limitValue,
} from "@/lib/usage"
import { handleError } from "@/utils"

const usageLimitsQueryKey = ["usage", "limits"]

const STATE: Record<BudgetState, { tone: StatusTone; label: string }> = {
  within: { tone: "positive", label: N_("Within the monthly budget") },
  warning: {
    tone: "warning",
    label: N_("Most of the monthly budget is used"),
  },
  exhausted: {
    tone: "warning",
    label: N_("Monthly budget used up: new agent turns are refused"),
  },
}

export const UsageLimits = ({
  organizationId,
}: {
  organizationId: string | null
}) => {
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()
  const { data: limits, error } = useQuery(
    tenantQueryOptions(
      usageLimitsQueryKey,
      organizationId,
      async (options) => (await UsageService.readUsageLimits(options)).data,
    ),
  )
  const save = useMutation({
    mutationFn: (body: UsageLimitsUpdate) =>
      UsageService.updateUsageLimits({
        ...onOrganization(organizationId),
        body,
      }),
    onSuccess: () => showSuccessToast(t("Usage limits saved")),
    onError: handleError.bind(showErrorToast),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: usageLimitsQueryKey }),
  })
  if (error)
    return (
      <p className="text-muted-foreground">
        {t("The usage limits could not be loaded.")}
      </p>
    )
  if (!limits) return null
  return (
    <LimitsForm
      key={`${limits.monthly_budget}-${limits.daily_turns_per_user}`}
      limits={limits}
      saving={save.isPending}
      onSave={save.mutate}
    />
  )
}

interface LimitsFormProps {
  limits: Limits
  saving: boolean
  onSave: (body: UsageLimitsUpdate) => void
}

// The form starts from the limits in force (mounted again when they change).
const LimitsForm = ({ limits, saving, onSave }: LimitsFormProps) => {
  // A value stored above a cap lowered later starts at the cap, with a notice.
  const budgetStart = limitDraft(
    limits.monthly_budget,
    limits.max_monthly_budget,
  )
  const turnsStart = limitDraft(
    limits.daily_turns_per_user,
    limits.max_daily_turns_per_user,
  )
  const [budget, setBudget] = useState<LimitDraft>(budgetStart.draft)
  const [turns, setTurns] = useState<LimitDraft>(turnsStart.draft)
  const budgetValue = limitValue(
    budget,
    limits.min_monthly_budget,
    limits.max_monthly_budget,
  )
  const turnsValue = limitValue(
    turns,
    limits.min_daily_turns_per_user,
    limits.max_daily_turns_per_user,
  )
  const state = STATE[budgetState(limits)]
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <StatCard
          label={t("Tokens used this month")}
          value={`${formatCount(limits.tokens_used)} / ${formatCount(limits.budget_in_force)}`}
          note={t(
            "{{percent}}% of the monthly budget, warnings at {{thresholds}}%",
            {
              percent: limits.percent_used,
              thresholds: limits.warning_thresholds.join("% / "),
            },
          )}
        />
        <StatCard
          label={t("Agent turns per person per day")}
          value={formatCount(limits.daily_turns_in_force)}
        />
      </div>
      <StatusLabel tone={state.tone} label={t(state.label)} />
      <p className="text-sm text-muted-foreground">
        {t("The budget renews on {{date}}.", {
          date: formatDateTime(limits.budget_resets_at),
        })}
      </p>
      <div className="grid max-w-2xl gap-4 sm:grid-cols-2">
        <LimitField
          id="monthly-budget"
          label={t("Monthly token budget")}
          draft={budget}
          onChange={setBudget}
          platformDefault={limits.default_monthly_budget}
          min={limits.min_monthly_budget}
          max={limits.max_monthly_budget}
          customLabel={t("Custom, in tokens")}
          unit={t("tokens")}
          heldToCap={budgetStart.heldToCap}
          disabled={saving}
        />
        <LimitField
          id="daily-turns"
          label={t("Agent turns per person per day")}
          draft={turns}
          onChange={setTurns}
          platformDefault={limits.default_daily_turns_per_user}
          min={limits.min_daily_turns_per_user}
          max={limits.max_daily_turns_per_user}
          customLabel={t("Custom, in turns")}
          unit={t("turns")}
          heldToCap={turnsStart.heldToCap}
          disabled={saving}
        />
      </div>
      <Button
        variant="outline"
        className="self-start"
        disabled={
          budgetValue === undefined ||
          turnsValue === undefined ||
          (budgetValue === limits.monthly_budget &&
            turnsValue === limits.daily_turns_per_user) ||
          saving
        }
        onClick={() =>
          budgetValue !== undefined &&
          turnsValue !== undefined &&
          onSave({
            monthly_budget: budgetValue,
            daily_turns_per_user: turnsValue,
          })
        }
      >
        {t("Save limits")}
      </Button>
      <p className="text-sm text-muted-foreground">
        {t(
          "Months and days are counted in UTC; times are shown in your time zone. A turn already running when the budget is used up finishes.",
        )}
      </p>
    </div>
  )
}

interface LimitFieldProps {
  id: string
  label: string
  draft: LimitDraft
  onChange: (draft: LimitDraft) => void
  platformDefault: number
  min: number
  max: number
  customLabel: string
  unit: string
  disabled: boolean
  /** The value stored is above the platform cap and is held to it. */
  heldToCap: boolean
}

// One limit: the platform default, or a whole number from `min` to `max`.
const LimitField = ({
  draft,
  onChange,
  platformDefault,
  min,
  max,
  unit,
  heldToCap,
  ...field
}: LimitFieldProps) => (
  <PresetOrCustom
    {...field}
    value={draft.choice}
    options={[
      {
        value: NONE,
        label: t("Platform default ({{value}})", {
          value: formatCount(platformDefault),
        }),
      },
    ]}
    onChange={(choice) => onChange({ ...draft, choice })}
    customValue={draft.custom}
    onCustomChange={(custom) => onChange({ ...draft, custom })}
    input={{ kind: "number", min, max, unit }}
    error={
      limitValue(draft, min, max) === undefined
        ? t("Enter a whole number from {{min}} to {{max}}.", {
            min: formatCount(min),
            max: formatCount(max),
          })
        : null
    }
    hint={
      heldToCap
        ? t("Held to the platform maximum of {{max}}.", {
            max: formatCount(max),
          })
        : undefined
    }
  />
)

export default UsageLimits
