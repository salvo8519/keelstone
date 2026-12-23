// Keelstone (block B): the breakdowns of an organization's token usage. Every table ends with the
// same token columns; calls whose tokens were estimated (the provider reported none) are shown
// apart, as a warning when there are any.
import type { ColumnDef, RowData } from "@tanstack/react-table"

import type {
  UsageConversationRead,
  UsageDayRead,
  UsageUserRead,
} from "@/client"
import type { DataTableFeatures } from "@/components/Common/DataTable"
import { StatusLabel } from "@/components/Common/StatusLabel"
import { t } from "@/i18n"
import { formatCount } from "@/lib/numbers"
import { usagePrincipal } from "@/lib/usage"

type Columns<T extends RowData> = ColumnDef<DataTableFeatures, T>[]

/** The totals every breakdown row carries (UsageTotals in the API). */
type UsageTotals = Pick<
  UsageDayRead,
  | "calls"
  | "input_tokens"
  | "output_tokens"
  | "cached_tokens"
  | "estimated_calls"
>

/** The number of estimated calls, marked when there are any. */
export const EstimatedCalls = ({ count }: { count: number }) =>
  count > 0 ? (
    <StatusLabel
      tone="warning"
      label={formatCount(count)}
      title={t("Tokens estimated: the provider reported no counts")}
    />
  ) : (
    formatCount(count)
  )

const totalColumns = <T extends RowData & UsageTotals>(): Columns<T> => [
  {
    accessorKey: "calls",
    header: t("Calls"),
    cell: ({ row }) => formatCount(row.original.calls),
  },
  {
    accessorKey: "input_tokens",
    header: t("Input tokens"),
    cell: ({ row }) => formatCount(row.original.input_tokens),
  },
  {
    accessorKey: "output_tokens",
    header: t("Output tokens"),
    cell: ({ row }) => formatCount(row.original.output_tokens),
  },
  {
    accessorKey: "cached_tokens",
    header: t("Cached tokens"),
    cell: ({ row }) => formatCount(row.original.cached_tokens),
  },
  {
    accessorKey: "estimated_calls",
    header: t("Estimated calls"),
    cell: ({ row }) => <EstimatedCalls count={row.original.estimated_calls} />,
  },
]

export const dayColumns = (): Columns<UsageDayRead> => [
  { accessorKey: "day", header: t("Day") },
  { accessorKey: "model", header: t("Model") },
  { accessorKey: "provider", header: t("Provider") },
  ...totalColumns<UsageDayRead>(),
]

/** The author of a row, in the language of the interface. */
const principalLabel = (row: UsageUserRead): string => {
  const principal = usagePrincipal(row)
  switch (principal.kind) {
    case "member":
      return principal.label
    case "former_member":
      return t("Former member {{id}}", { id: principal.id })
    case "api_key":
      return t("API key {{name}}", { name: principal.label })
    case "deleted":
      return t("Deleted account")
  }
}

export const userColumns = (): Columns<UsageUserRead> => [
  {
    id: "principal",
    header: t("User or API key"),
    cell: ({ row }) => principalLabel(row.original),
  },
  ...totalColumns<UsageUserRead>(),
]

export const conversationColumns = (): Columns<UsageConversationRead> => [
  {
    id: "conversation",
    header: t("Conversation"),
    cell: ({ row }) =>
      row.original.conversation_id === null ||
      row.original.conversation_id === undefined
        ? t("Deleted conversation")
        : (row.original.title ?? t("Not visible to you")),
  },
  ...totalColumns<UsageConversationRead>(),
]
