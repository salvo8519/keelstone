// Keelstone: API keys of the active organization (owners and administrators).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { useEffect, useState, useSyncExternalStore } from "react"

import { type ApiKeyRead, ApiKeysService } from "@/client"
import CreateApiKey, {
  apiKeysQueryKey,
} from "@/components/ApiKeys/CreateApiKey"
import ShowToken from "@/components/ApiKeys/ShowToken"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import useCustomToast from "@/hooks/useCustomToast"
import useOrganizations, {
  useActiveOrganizationId,
} from "@/hooks/useOrganizations"
import { N_, t } from "@/i18n"
import { formatDateTime } from "@/lib/dates"
import { organizationName } from "@/lib/organizations"
import { onOrganization, session, tenantQueryOptions } from "@/lib/session"
import { handleError } from "@/utils"

export const Route = createFileRoute("/_layout/api-keys")({
  component: ApiKeys,
  head: () => ({ meta: [{ title: t("API keys") }] }),
})

function status(key: ApiKeyRead) {
  const now = Date.now()
  if (key.revoked_at && new Date(key.revoked_at).getTime() <= now)
    return N_("Revoked")
  if (key.expires_at && new Date(key.expires_at).getTime() <= now)
    return N_("Expired")
  if (key.revoked_at) return N_("Rotating")
  return N_("Active")
}

// Keelstone: the page belongs to one organization. A switch mounts it again (key), which closes
// an open dialog; every request of the page carries the organization it shows (onOrganization),
// even one sent during the switch. The secret of a key is shown once, so it is kept above the
// keyed page, with the organization of the key: a key created during a switch still shows it.
function ApiKeys() {
  const organizationId = useActiveOrganizationId()
  const { organizations } = useOrganizations()
  const [shown, setShown] = useState<{
    token: string
    organizationId: string | null
  } | null>(null)
  // A sign-out, here or in another tab, takes the secret off the screen.
  const signedIn = useSyncExternalStore(session.subscribe, session.isSignedIn)
  useEffect(() => {
    if (!signedIn) setShown(null)
  }, [signedIn])
  return (
    <>
      <OrganizationApiKeys
        key={organizationId ?? "personal"}
        organizationId={organizationId}
        onToken={(token) => setShown({ token, organizationId })}
      />
      <ShowToken
        token={shown?.token ?? null}
        organizationName={
          shown
            ? organizationName(organizations, shown.organizationId)
            : undefined
        }
        onClose={() => setShown(null)}
      />
    </>
  )
}

function OrganizationApiKeys({
  organizationId,
  onToken,
}: {
  organizationId: string | null
  onToken: (token: string) => void
}) {
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()
  const { data: keys, error } = useQuery(
    tenantQueryOptions(
      apiKeysQueryKey,
      organizationId,
      async (options) => (await ApiKeysService.listApiKeys(options)).data,
    ),
  )
  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: apiKeysQueryKey })

  const rotate = useMutation({
    mutationFn: (keyId: string) =>
      ApiKeysService.rotateApiKey({
        ...onOrganization(organizationId),
        path: { key_id: keyId },
        body: { grace_minutes: 60 },
      }),
    onSuccess: (response) => onToken(response.data.token),
    onError: handleError.bind(showErrorToast),
    onSettled: refresh,
  })
  const revoke = useMutation({
    mutationFn: (keyId: string) =>
      ApiKeysService.revokeApiKey({
        ...onOrganization(organizationId),
        path: { key_id: keyId },
      }),
    onSuccess: () => showSuccessToast(t("API key revoked")),
    onError: handleError.bind(showErrorToast),
    onSettled: refresh,
  })

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">{t("API keys")}</h1>
          <p className="text-muted-foreground">
            {t("Keys let other systems act on the active organization.")}
          </p>
        </div>
        <CreateApiKey organizationId={organizationId} onCreated={onToken} />
      </div>
      {error ? (
        <p className="text-muted-foreground">
          {t(
            "Only owners and administrators of the organization manage its keys.",
          )}
        </p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t("Name")}</TableHead>
              <TableHead>{t("Key")}</TableHead>
              <TableHead>{t("Scopes")}</TableHead>
              <TableHead>{t("Last used")}</TableHead>
              <TableHead>{t("Expires")}</TableHead>
              <TableHead>{t("Status")}</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {(keys ?? []).map((key) => {
              const state = status(key)
              return (
                <TableRow key={key.id}>
                  <TableCell className="font-medium">{key.name}</TableCell>
                  <TableCell className="font-mono">{key.prefix}</TableCell>
                  {/* Keelstone: the scopes wrap, so the actions stay in view on a laptop screen. */}
                  <TableCell wrap>{key.scopes.join(", ")}</TableCell>
                  <TableCell>{formatDateTime(key.last_used_at)}</TableCell>
                  <TableCell>{formatDateTime(key.expires_at)}</TableCell>
                  <TableCell>
                    <Badge
                      variant={state === "Active" ? "default" : "secondary"}
                    >
                      {t(state)}
                    </Badge>
                  </TableCell>
                  <TableCell>
                    {/* Keelstone: the flex box is inside the cell; a flex cell lost its
                        vertical alignment with the rest of the row. */}
                    {state === "Active" && (
                      <div className="flex gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => rotate.mutate(key.id)}
                        >
                          {t("Rotate")}
                        </Button>
                        <Button
                          size="sm"
                          variant="destructive"
                          onClick={() => revoke.mutate(key.id)}
                        >
                          {t("Revoke")}
                        </Button>
                      </div>
                    )}
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      )}
    </div>
  )
}
