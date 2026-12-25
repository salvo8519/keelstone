// Keelstone: the maximum age of the organization's API keys, set by its owners and
// administrators: none, a preset or a custom number of days within the bounds of the key policy.
// It caps the keys created and rotated from then on; a change is confirmed first. An
// administrator may tighten it, only an owner raises or removes it (the API refuses otherwise).
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"

import { ApiKeysService } from "@/client"
import ConfirmDialog from "@/components/Common/ConfirmDialog"
import PresetOrCustom from "@/components/Common/PresetOrCustom"
import { Button } from "@/components/ui/button"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { formatDays } from "@/lib/dates"
import { CUSTOM, maxAgeChoice, NONE, resolveMaxAge } from "@/lib/periods"
import { onOrganization } from "@/lib/session"
import { handleError } from "@/utils"
import { apiKeyPolicyQueryKey, useApiKeyPolicy } from "./policy"

// The change waiting for confirmation: a number of days, null for no maximum.
type Pending = { days: number | null } | null

const MaxKeyAge = ({ organizationId }: { organizationId: string | null }) => {
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()
  const { data: policy } = useApiKeyPolicy(organizationId)
  const [pending, setPending] = useState<Pending>(null)
  // The choice shown: the maximum in force until the person picks another.
  const [chosen, setChosen] = useState<string | null>(null)
  const [customDays, setCustomDays] = useState<string | null>(null)
  const update = useMutation({
    mutationFn: (days: number | null) =>
      ApiKeysService.updateApiKeyPolicy({
        ...onOrganization(organizationId),
        body: { max_age_days: days },
      }),
    onSuccess: () => showSuccessToast(t("Maximum key age saved")),
    onError: handleError.bind(showErrorToast),
    onSettled: () => {
      setPending(null)
      setChosen(null)
      setCustomDays(null)
      queryClient.invalidateQueries({ queryKey: apiKeyPolicyQueryKey })
    },
  })
  if (!policy) return null
  const choice = chosen ?? maxAgeChoice(policy)
  const custom =
    customDays ?? (policy.max_age_days ? String(policy.max_age_days) : "")
  const customAge =
    choice === CUSTOM ? resolveMaxAge(CUSTOM, custom, policy) : null
  return (
    <div className="flex max-w-md flex-col gap-2">
      <PresetOrCustom
        id="max-key-age"
        label={t("Maximum key age")}
        value={choice}
        options={[
          { value: NONE, label: t("No maximum") },
          ...policy.max_age_days_choices.map((days) => ({
            value: String(days),
            label: formatDays(days),
          })),
        ]}
        onChange={(value) => {
          setChosen(value)
          if (value !== CUSTOM) setPending(resolveMaxAge(value, "", policy))
        }}
        customLabel={t("Custom, in days")}
        customValue={custom}
        onCustomChange={setCustomDays}
        input={{
          kind: "number",
          min: policy.min_max_age_days,
          max: policy.max_key_lifetime_days,
          unit: t("days"),
        }}
        error={
          choice === CUSTOM && customAge === null
            ? t("Enter a whole number of days from {{min}} to {{max}}.", {
                min: policy.min_max_age_days,
                max: policy.max_key_lifetime_days,
              })
            : null
        }
        disabled={update.isPending}
      />
      {choice === CUSTOM && (
        <Button
          variant="outline"
          className="self-start"
          disabled={
            customAge === null ||
            customAge.days === policy.max_age_days ||
            update.isPending
          }
          onClick={() => setPending(customAge)}
        >
          {t("Apply")}
        </Button>
      )}
      <p className="text-sm text-muted-foreground">
        {t(
          "New and rotated keys expire within this age. Existing keys keep their expiry until their next rotation.",
        )}
      </p>
      <ConfirmDialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (open || update.isPending) return
          setPending(null)
          // A preset not confirmed: show the maximum in force again.
          if (chosen !== CUSTOM) setChosen(null)
        }}
        title={t("Change the maximum key age")}
        description={
          pending?.days
            ? t(
                "Keys created or rotated from now on expire within {{age}}. Existing keys keep their expiry until their next rotation.",
                { age: formatDays(pending.days) },
              )
            : t(
                "Keys created or rotated from now on have no maximum age. Existing keys keep their expiry.",
              )
        }
        confirmLabel={t("Save")}
        loading={update.isPending}
        onConfirm={() => pending && update.mutate(pending.days)}
      />
    </div>
  )
}

export default MaxKeyAge
