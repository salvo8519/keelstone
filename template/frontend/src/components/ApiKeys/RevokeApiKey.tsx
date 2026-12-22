// Keelstone: the button that revokes an API key of an organization, on every screen that lists
// keys (the keys page, the members screen).
import { useMutation, useQueryClient } from "@tanstack/react-query"

import { ApiKeysService } from "@/client"
import { LoadingButton } from "@/components/ui/loading-button"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { onOrganization } from "@/lib/session"
import { handleError } from "@/utils"
import { apiKeysQueryKey } from "./CreateApiKey"

interface RevokeApiKeyProps {
  organizationId: string | null
  keyId: string
}

const RevokeApiKey = ({ organizationId, keyId }: RevokeApiKeyProps) => {
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()
  const revoke = useMutation({
    mutationFn: () =>
      ApiKeysService.revokeApiKey({
        ...onOrganization(organizationId),
        path: { key_id: keyId },
      }),
    onSuccess: () => showSuccessToast(t("API key revoked")),
    onError: handleError.bind(showErrorToast),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: apiKeysQueryKey }),
  })
  return (
    <LoadingButton
      size="sm"
      variant="destructive"
      loading={revoke.isPending}
      onClick={() => revoke.mutate()}
    >
      {t("Revoke")}
    </LoadingButton>
  )
}

export default RevokeApiKey
