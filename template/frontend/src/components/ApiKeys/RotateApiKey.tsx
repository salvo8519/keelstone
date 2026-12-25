// Keelstone: rotate an API key, choosing how long the old key keeps working (the overlap the
// systems that use it need to switch over; none for a key that leaked). The dialog states the
// expiry the replacement gets (renewed_expires_at, computed by the API) and that no overlap stops
// the systems that use the key at once.
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"

import { ApiKeysService } from "@/client"
import OptionSelect from "@/components/Common/OptionSelect"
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
import { Label } from "@/components/ui/label"
import { LoadingButton } from "@/components/ui/loading-button"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { formatDateTime, formatDuration } from "@/lib/dates"
import { onOrganization } from "@/lib/session"
import { handleError } from "@/utils"
import { apiKeysQueryKey } from "./CreateApiKey"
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
  const [chosen, setChosen] = useState<number | null>(null)
  const queryClient = useQueryClient()
  const { showErrorToast } = useCustomToast()
  const { data: policy } = useApiKeyPolicy(organizationId)
  const grace = chosen ?? policy?.default_grace_minutes
  const rotate = useMutation({
    mutationFn: (minutes: number) =>
      ApiKeysService.rotateApiKey({
        ...onOrganization(organizationId),
        path: { key_id: keyId },
        body: { grace_minutes: minutes },
      }),
    onSuccess: (response) => {
      setIsOpen(false)
      onRotated(response.data.token)
    },
    onError: handleError.bind(showErrorToast),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: apiKeysQueryKey }),
  })
  return (
    <Dialog open={isOpen} onOpenChange={setIsOpen}>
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
        <div className="grid gap-2 py-4">
          <Label htmlFor={`grace-${keyId}`}>{t("Overlap")}</Label>
          <OptionSelect
            id={`grace-${keyId}`}
            label={t("Overlap")}
            value={grace === undefined ? "" : String(grace)}
            options={(policy?.grace_minutes_choices ?? []).map((minutes) => ({
              value: String(minutes),
              label: graceLabel(minutes),
            }))}
            onChange={(value) => setChosen(Number(value))}
            disabled={!policy}
          />
          <p className="text-sm text-muted-foreground">
            {renewedExpiresAt
              ? t("The new key expires on {{date}}.", {
                  date: formatDateTime(renewedExpiresAt),
                })
              : t("The new key does not expire.")}
          </p>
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
            disabled={grace === undefined}
            onClick={() => grace !== undefined && rotate.mutate(grace)}
          >
            {t("Rotate")}
          </LoadingButton>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export default RotateApiKey
