// Keelstone: rotate an API key, choosing how long the old key keeps working (the overlap the
// systems that use it need to switch over: a preset, none for a key that leaked, or a custom
// number of hours) and when the replacement expires (the same duration as before by default,
// renewed_expires_at computed by the API, or a preset or custom date: ExpiryField). The dialog
// warns that no overlap stops the systems that use the key at once.
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"

import { type ApiKeyRotate, ApiKeysService } from "@/client"
import PresetOrCustom from "@/components/Common/PresetOrCustom"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { LoadingButton } from "@/components/ui/loading-button"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { formatDuration } from "@/lib/dates"
import {
  CUSTOM,
  maxGraceHours,
  RENEW,
  resolveExpiry,
  resolveGrace,
} from "@/lib/periods"
import { onOrganization } from "@/lib/session"
import { handleError } from "@/utils"
import { apiKeysQueryKey } from "./CreateApiKey"
import ExpiryField from "./ExpiryField"
import { useApiKeyPolicy } from "./policy"

interface RotateApiKeyProps {
  organizationId: string | null
  keyId: string
  keyName: string
  /** When the replacement would expire (the list of keys); null when it would not expire. */
  renewedExpiresAt?: string | null
  onRotated: (token: string) => void
}

const graceLabel = (minutes: number): string =>
  minutes === 0 ? t("No overlap") : formatDuration(minutes)

const RotateApiKey = ({
  organizationId,
  keyId,
  keyName,
  renewedExpiresAt,
  onRotated,
}: RotateApiKeyProps) => {
  const [isOpen, setIsOpen] = useState(false)
  const [overlap, setOverlap] = useState<string | null>(null)
  const [customHours, setCustomHours] = useState("")
  const [expiry, setExpiry] = useState(RENEW)
  const [customDate, setCustomDate] = useState("")
  const [openedAt, setOpenedAt] = useState(() => Date.now())
  const queryClient = useQueryClient()
  const { showErrorToast } = useCustomToast()
  const { data: policy } = useApiKeyPolicy(organizationId)
  const overlapChoice =
    overlap ?? (policy ? String(policy.default_grace_minutes) : "")
  const grace = policy ? resolveGrace(overlapChoice, customHours, policy) : null
  const rotate = useMutation({
    mutationFn: (body: ApiKeyRotate) =>
      ApiKeysService.rotateApiKey({
        ...onOrganization(organizationId),
        path: { key_id: keyId },
        body,
      }),
    onSuccess: (response) => {
      setIsOpen(false)
      onRotated(response.data.token)
    },
    onError: handleError.bind(showErrorToast),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: apiKeysQueryKey }),
  })
  const submit = () => {
    if (!policy || grace === null) return
    const resolved = resolveExpiry(expiry, customDate, policy, Date.now())
    if ("problem" in resolved) return
    // Without expires_at the API renews the key: the same duration as before.
    rotate.mutate(
      "expiresAt" in resolved
        ? {
            grace_minutes: grace,
            expires_at: resolved.expiresAt?.toISOString() ?? null,
          }
        : { grace_minutes: grace },
    )
  }
  const onOpenChange = (open: boolean) => {
    if (open) setOpenedAt(Date.now())
    setIsOpen(open)
  }
  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogTrigger asChild>
        <Button size="sm" variant="outline">
          {t("Rotate")}
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t("Rotate {{name}}", { name: keyName })}</DialogTitle>
          <DialogDescription>
            {t(
              "A new key replaces this one, with the same scopes and history. The old key keeps working for the overlap you choose.",
            )}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-4">
          {policy && (
            <PresetOrCustom
              id={`grace-${keyId}`}
              label={t("Overlap")}
              value={overlapChoice}
              options={policy.grace_minutes_choices.map((minutes) => ({
                value: String(minutes),
                label: graceLabel(minutes),
              }))}
              onChange={setOverlap}
              customLabel={t("Custom, in hours")}
              customValue={customHours}
              onCustomChange={setCustomHours}
              input={{
                kind: "number",
                min: 0,
                max: maxGraceHours(policy),
                unit: t("hours"),
              }}
              error={
                overlapChoice === CUSTOM && grace === null
                  ? t("Enter a whole number of hours from 0 to {{max}}.", {
                      max: maxGraceHours(policy),
                    })
                  : null
              }
            />
          )}
          {policy && (
            <ExpiryField
              id={`expiry-${keyId}`}
              policy={policy}
              choice={expiry}
              onChoice={setExpiry}
              customDate={customDate}
              onCustomDate={setCustomDate}
              renewal={{ expiresAt: renewedExpiresAt ?? null }}
              now={openedAt}
            />
          )}
          {grace === 0 && (
            <Alert variant="destructive">
              <AlertDescription>
                {t(
                  "Without an overlap the old key stops at once: the systems that use it fail until they switch to the new key.",
                )}
              </AlertDescription>
            </Alert>
          )}
        </div>
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline" disabled={rotate.isPending}>
              {t("Cancel")}
            </Button>
          </DialogClose>
          <LoadingButton
            loading={rotate.isPending}
            disabled={grace === null}
            onClick={submit}
          >
            {t("Rotate")}
          </LoadingButton>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export default RotateApiKey
