// Keelstone: API keys of the active organization (owners and administrators).
import { useQuery } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { useEffect, useState, useSyncExternalStore } from "react"

import { ApiKeysService } from "@/client"
import CreateApiKey, {
  apiKeysQueryKey,
} from "@/components/ApiKeys/CreateApiKey"
import MaxKeyAge from "@/components/ApiKeys/MaxKeyAge"
import { useApiKeyPolicy } from "@/components/ApiKeys/policy"
import RevokeApiKey from "@/components/ApiKeys/RevokeApiKey"
import RotateApiKey from "@/components/ApiKeys/RotateApiKey"
import ShowToken from "@/components/ApiKeys/ShowToken"
import { StatusLabel } from "@/components/Common/StatusLabel"
import { Badge } from "@/components/ui/badge"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import useOrganizations, {
  useActiveOrganizationId,
} from "@/hooks/useOrganizations"
import { N_, t } from "@/i18n"
import {
  type ApiKeyState,
  ageInDays,
  apiKeyState,
  expiresSoon,
} from "@/lib/apiKeys"
import { formatDateTime, formatDays } from "@/lib/dates"
import { organizationName } from "@/lib/organizations"
import { session, tenantQueryOptions } from "@/lib/session"

export const Route = createFileRoute("/_layout/api-keys")({
  component: ApiKeys,
  head: () => ({ meta: [{ title: t("API keys") }] }),
})

// The label of each state of a key (src/lib/apiKeys.ts).
const STATE_LABELS: Record<ApiKeyState, string> = {
  active: N_("Active"),
  rotating: N_("Rotating"),
  expired: N_("Expired"),
  revoked: N_("Revoked"),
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
  const { data: keys, error } = useQuery(
    tenantQueryOptions(
      apiKeysQueryKey,
      organizationId,
      async (options) => (await ApiKeysService.listApiKeys(options)).data,
    ),
  )
  const { data: policy } = useApiKeyPolicy(organizationId)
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
        <>
          <MaxKeyAge organizationId={organizationId} />
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("Name")}</TableHead>
                <TableHead>{t("Key")}</TableHead>
                <TableHead>{t("Scopes")}</TableHead>
                <TableHead>{t("Age")}</TableHead>
                <TableHead>{t("Last used")}</TableHead>
                <TableHead>{t("Expires")}</TableHead>
                <TableHead>{t("Status")}</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {(keys ?? []).map((key) => {
                const state = apiKeyState(key)
                return (
                  <TableRow key={key.id}>
                    <TableCell className="font-medium">{key.name}</TableCell>
                    <TableCell className="font-mono">{key.prefix}</TableCell>
                    {/* Keelstone: the scopes wrap, so the actions stay in view on a laptop screen. */}
                    <TableCell wrap>{key.scopes.join(", ")}</TableCell>
                    <TableCell>
                      {formatDays(ageInDays(key.created_at))}
                    </TableCell>
                    <TableCell>{formatDateTime(key.last_used_at)}</TableCell>
                    <TableCell>
                      {formatDateTime(key.expires_at)}
                      {policy &&
                        expiresSoon(key, policy.expiry_warning_days) && (
                          <StatusLabel
                            tone="warning"
                            label={t("Expires soon")}
                            title={t("Rotate it before it expires.")}
                          />
                        )}
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={state === "active" ? "default" : "secondary"}
                      >
                        {t(STATE_LABELS[state])}
                      </Badge>
                    </TableCell>
                    <TableCell>
                      {/* Keelstone: the flex box is inside the cell; a flex cell lost its
                        vertical alignment with the rest of the row. */}
                      {state === "active" && (
                        <div className="flex gap-2">
                          <RotateApiKey
                            organizationId={organizationId}
                            keyId={key.id}
                            keyName={key.name}
                            renewedExpiresAt={key.renewed_expires_at}
                            onRotated={onToken}
                          />
                          <RevokeApiKey
                            organizationId={organizationId}
                            keyId={key.id}
                          />
                        </div>
                      )}
                    </TableCell>
                  </TableRow>
                )
              })}
            </TableBody>
          </Table>
        </>
      )}
    </div>
  )
}
