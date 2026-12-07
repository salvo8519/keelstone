// Keelstone: the query of one page of the members of an organization (tenant data).
import { MembersService } from "@/client"
import type { OffsetQuery } from "@/lib/pagination"

/** The key holds the organization: a page of one organization is never shown for another. */
export function membersQueryKey(organizationId: string, query: OffsetQuery) {
  return ["organizations", organizationId, "members", query] as const
}

export function membersQueryOptions(
  organizationId: string,
  query: OffsetQuery,
) {
  return {
    queryKey: membersQueryKey(organizationId, query),
    queryFn: async () =>
      (
        await MembersService.listMembers({
          path: { org_id: organizationId },
          query,
        })
      ).data,
  }
}
