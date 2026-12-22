// Keelstone (block B): the public links of the active organization's conversations, for its owners
// and administrators, who revoke any of them (audited by the API). Only the conversation's title
// and the link's creator are shown, never the messages.
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"
import { useState } from "react"

import { MembersService, type OrganizationLinkRead } from "@/client"
import {
  DataTable,
  type DataTableFeatures,
} from "@/components/Common/DataTable"
import { LoadingButton } from "@/components/ui/loading-button"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { formatDateTime } from "@/lib/dates"
import { firstPage, offsetQuery } from "@/lib/pagination"
import { handleError } from "@/utils"

const linksKey = (organizationId: string) =>
  ["organizations", organizationId, "links"] as const

const RevokeLink = ({
  organizationId,
  linkId,
}: {
  organizationId: string
  linkId: string
}) => {
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()
  const revoke = useMutation({
    mutationFn: () =>
      MembersService.revokeOrganizationLink({
        path: { org_id: organizationId, share_id: linkId },
      }),
    onSuccess: () => showSuccessToast(t("Link revoked")),
    onError: handleError.bind(showErrorToast),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: linksKey(organizationId) }),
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

const linkColumns = (
  organizationId: string,
): ColumnDef<DataTableFeatures, OrganizationLinkRead>[] => [
  {
    accessorKey: "conversation_title",
    header: t("Conversation"),
    cell: ({ row }) => row.original.conversation_title ?? t("Untitled"),
  },
  {
    accessorKey: "shared_by_email",
    header: t("Created by"),
    cell: ({ row }) => row.original.shared_by_email ?? "",
  },
  {
    accessorKey: "created_at",
    header: t("Created"),
    cell: ({ row }) => formatDateTime(row.original.created_at),
  },
  {
    id: "actions",
    header: t("Actions"),
    cell: ({ row }) => (
      <RevokeLink organizationId={organizationId} linkId={row.original.id} />
    ),
  },
]

/** The public links of the organization, one page at a time, with the action that revokes each. */
export const OrganizationLinks = ({
  organizationId,
}: {
  organizationId: string
}) => {
  const [pagination, setPagination] = useState(firstPage)
  const query = offsetQuery(pagination)
  const { data, isPlaceholderData } = useQuery({
    queryKey: [...linksKey(organizationId), query],
    queryFn: async () =>
      (
        await MembersService.listOrganizationLinks({
          path: { org_id: organizationId },
          query,
        })
      ).data,
    placeholderData: keepPreviousData,
  })
  return (
    <DataTable
      columns={linkColumns(organizationId)}
      data={data?.items ?? []}
      serverPagination={{
        pagination,
        onPaginationChange: setPagination,
        rowCount: data?.total ?? 0,
        loading: isPlaceholderData,
        pending: data === undefined,
      }}
    />
  )
}
