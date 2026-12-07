// Keelstone: the organizations of the signed-in user and the active one.
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useSyncExternalStore } from "react"

import { type OrganizationRead, OrganizationsService } from "@/client"
import { resolveActiveOrganization, shouldAdopt } from "@/lib/organizations"
import { session, settleActiveOrganization } from "@/lib/session"

export const organizationsQueryKey = ["organizations"]

/**
 * The id of the organization stored as active, re-read on every change (this tab or another),
 * so a switch re-renders every screen that shows it or keys a query with it (tenantQueryKey).
 */
export const useActiveOrganizationId = () =>
  useSyncExternalStore(session.subscribe, session.activeOrganization)

const useOrganizations = () => {
  const queryClient = useQueryClient()
  const { data, dataUpdatedAt, isLoading } = useQuery({
    queryKey: organizationsQueryKey,
    queryFn: async () => (await OrganizationsService.listOrganizations()).data,
  })
  const organizations: OrganizationRead[] = data?.items ?? []
  const storedId = useActiveOrganizationId()
  const { active, adopt } = resolveActiveOrganization(organizations, storedId)

  useEffect(() => {
    if (shouldAdopt(adopt, session.isSignedIn(), session.activeOrganization()))
      session.setActiveOrganization(adopt)
  }, [adopt])

  // Keyed on the time of the list, not its content: a list loaded again with the same content
  // settles the choice again (the content is shared between equal answers).
  useEffect(() => {
    if (!dataUpdatedAt) return
    const ids = (
      queryClient.getQueryData<typeof data>(organizationsQueryKey)?.items ?? []
    ).map((org) => org.id)
    void settleActiveOrganization(
      ids,
      async () =>
        (
          await queryClient.fetchQuery({
            queryKey: organizationsQueryKey,
            queryFn: async () =>
              (
                await OrganizationsService.listOrganizations()
              ).data,
            staleTime: 0,
          })
        ).items.map((org) => org.id),
      () => queryClient.invalidateQueries(),
    )
  }, [dataUpdatedAt, queryClient])

  const switchTo = (organizationId: string) => {
    session.setActiveOrganization(organizationId)
    // Every cached answer belonged to the previous organization.
    queryClient.invalidateQueries()
  }

  return { organizations, active, switchTo, isLoading }
}

export default useOrganizations
