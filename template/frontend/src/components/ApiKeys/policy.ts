// Keelstone: the key policy of an organization (GET /api-keys/policy), the one source of the
// overlaps a rotation offers, the maximum age of keys and when a key expires soon.
import { useQuery } from "@tanstack/react-query"

import { ApiKeysService } from "@/client"
import { tenantQueryOptions } from "@/lib/session"

export const apiKeyPolicyQueryKey = ["api-key-policy"]

export const useApiKeyPolicy = (organizationId: string | null) =>
  useQuery(
    tenantQueryOptions(
      apiKeyPolicyQueryKey,
      organizationId,
      async (options) => (await ApiKeysService.getApiKeyPolicy(options)).data,
    ),
  )
