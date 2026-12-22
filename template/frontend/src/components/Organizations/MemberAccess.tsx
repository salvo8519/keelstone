// Keelstone: suspend or resume a member's access to an organization. The member's other
// organizations and sessions are untouched; the API checks the roles.
import { useMutation, useQueryClient } from "@tanstack/react-query"

import { MembersService, type OrganizationMemberRead } from "@/client"
import { StatusLabel } from "@/components/Common/StatusLabel"
import { LoadingButton } from "@/components/ui/loading-button"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { handleError } from "@/utils"
import { membersKeyPrefix } from "./membersQuery"

const isSuspended = (member: OrganizationMemberRead) =>
  member.suspended_at != null

/** Whether the member's access to the organization is in force or suspended. */
export const MemberAccessStatus = ({
  member,
}: {
  member: OrganizationMemberRead
}) =>
  isSuspended(member) ? (
    <StatusLabel tone="warning" label={t("Suspended")} />
  ) : (
    <StatusLabel tone="positive" label={t("Granted")} />
  )

/** The button that suspends the member's access, or resumes it. */
export const MemberAccessAction = ({
  member,
}: {
  member: OrganizationMemberRead
}) => {
  const queryClient = useQueryClient()
  const { showSuccessToast, showErrorToast } = useCustomToast()
  const suspended = isSuspended(member)
  const mutation = useMutation({
    mutationFn: () => {
      const path = {
        org_id: member.organization_id,
        target_user_id: member.user_id,
      }
      return suspended
        ? MembersService.resumeMember({ path })
        : MembersService.suspendMember({ path })
    },
    // Keelstone: the API keys the member created stay active; the answer names them, and the
    // list of members shows them with the action that revokes each.
    onSuccess: ({ data }) => {
      const keys = data.api_keys ?? []
      showSuccessToast(
        suspended
          ? t("Access resumed")
          : keys.length > 0
            ? t(
                "Access suspended. API keys this member created stay active: {{count}}. Revoke them in the list of members.",
                { count: keys.length },
              )
            : t("Access suspended"),
      )
    },
    onError: (error: Error) => handleError.call(showErrorToast, error),
    onSettled: () =>
      queryClient.invalidateQueries({
        queryKey: membersKeyPrefix(member.organization_id),
      }),
  })
  return (
    <LoadingButton
      variant="outline"
      size="sm"
      loading={mutation.isPending}
      onClick={() => mutation.mutate()}
    >
      {suspended ? t("Resume access") : t("Suspend access")}
    </LoadingButton>
  )
}
