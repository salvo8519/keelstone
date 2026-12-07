// Keelstone: the organizations of the signed-in user and the active one.
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useSyncExternalStore } from "react"

import { type OrganizationRead, OrganizationsService } from "@/client"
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
  const { data, isLoading } = useQuery({
    queryKey: organizationsQueryKey,
    queryFn: async () => (await OrganizationsService.listOrganizations()).data,
  })
  const organizations: OrganizationRead[] = data?.items ?? []
  const storedId = useActiveOrganizationId()
  // Without a stored choice the backend uses the personal organization; show the same. A stored
  // choice missing from the list shows nothing until the list is loaded again (below).
  const active =
    storedId === null
      ? (organizations.find((org) => org.is_personal) ?? organizations[0])
      : organizations.find((org) => org.id === storedId)

  useEffect(() => {
    if (!data) return
    void settleActiveOrganization(
      data.items.map((org) => org.id),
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
  }, [data, queryClient])

  const switchTo = (organizationId: string) => {
    session.setActiveOrganization(organizationId)
    // Every cached answer belonged to the previous organization.
    queryClient.invalidateQueries()
  }

  return { organizations, active, switchTo, isLoading }
}

export default useOrganizations
