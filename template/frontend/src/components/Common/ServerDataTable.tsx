// Keelstone: a table whose pages are served by the API (`skip` and `limit`), one page at a time.
// The previous page stays shown while the next one loads. A new `queryKey` (another organization,
// another filter) is a new list: mount it with a `key` to start from its first page.
import { keepPreviousData, useQuery } from "@tanstack/react-query"
import type { ColumnDef, RowData } from "@tanstack/react-table"
import { useState } from "react"

import {
  DataTable,
  type DataTableFeatures,
} from "@/components/Common/DataTable"
import { firstPage, type OffsetQuery, offsetQuery } from "@/lib/pagination"

export interface Page<TData> {
  items: TData[]
  total: number
}

interface ServerDataTableProps<TData extends RowData> {
  columns: ColumnDef<DataTableFeatures, TData>[]
  queryKey: readonly unknown[]
  fetchPage: (query: OffsetQuery) => Promise<Page<TData>>
}

export function ServerDataTable<TData extends RowData>({
  columns,
  queryKey,
  fetchPage,
}: ServerDataTableProps<TData>) {
  const [pagination, setPagination] = useState(firstPage)
  const query = offsetQuery(pagination)
  const { data, isPlaceholderData } = useQuery({
    queryKey: [...queryKey, query],
    queryFn: () => fetchPage(query),
    placeholderData: keepPreviousData,
  })
  return (
    <DataTable
      columns={columns}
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
