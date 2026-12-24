// Keelstone: the maximum age of the organization's API keys, set by its owners and
// administrators. It caps the keys created and rotated from then on; a change is confirmed first.
// An administrator may tighten it, only an owner raises or removes it (the API refuses otherwise).
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"

import { ApiKeysService } from "@/client"
import ConfirmDialog from "@/components/Common/ConfirmDialog"
import OptionSelect from "@/components/Common/OptionSelect"
import { Label } from "@/components/ui/label"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { formatDays } from "@/lib/dates"
import { onOrganization } from "@/lib/session"
import { handleError } from "@/utils"
import { apiKeyPolicyQueryKey, useApiKeyPolicy } from "./policy"

const NONE = "none"

// The change waiting for confirmation: a number of days, null for no maximum.
type Pending = { days: number | null } | null

const MaxKeyAge = ({ organizationId }: { organizationId: string | null }) => {
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()
  const { data: policy } = useApiKeyPolicy(organizationId)
  const [pending, setPending] = useState<Pending>(null)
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
      queryClient.invalidateQueries({ queryKey: apiKeyPolicyQueryKey })
    },
  })
  if (!policy) return null
  return (
    <div className="flex max-w-md flex-col gap-2">
      <Label htmlFor="max-key-age">{t("Maximum key age")}</Label>
      <OptionSelect
        id="max-key-age"
        label={t("Maximum key age")}
        value={policy.max_age_days ? String(policy.max_age_days) : NONE}
        options={[
          { value: NONE, label: t("No maximum") },
          ...policy.max_age_days_choices.map((days) => ({
            value: String(days),
            label: formatDays(days),
          })),
        ]}
        onChange={(value) =>
          setPending({ days: value === NONE ? null : Number(value) })
        }
        disabled={update.isPending}
      />
      <p className="text-sm text-muted-foreground">
        {t(
          "New and rotated keys expire within this age. Existing keys keep their expiry until their next rotation.",
        )}
      </p>
      <ConfirmDialog
        open={pending !== null}
        onOpenChange={(open) => !open && !update.isPending && setPending(null)}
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
