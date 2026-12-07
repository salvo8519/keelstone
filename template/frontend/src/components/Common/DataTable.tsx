import {
  type ColumnDef,
  createPaginatedRowModel,
  flexRender,
  type RowData,
  rowPaginationFeature,
  tableFeatures,
  useTable,
} from "@tanstack/react-table"
import {
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
} from "lucide-react"
import { useEffect } from "react"
import { Trans } from "@/components/Common/Trans"
import { Button } from "@/components/ui/button"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { N_, t } from "@/i18n"
import {
  clampedPage,
  firstPage,
  PAGE_SIZES,
  type PaginationState,
  shownRange,
} from "@/lib/pagination"
import { cn } from "@/lib/utils"

const dataTableFeatures = tableFeatures({
  rowPaginationFeature,
  paginatedRowModel: createPaginatedRowModel(),
})

export type DataTableFeatures = typeof dataTableFeatures

/** Keelstone: pages served by the API. `data` is then the page shown, `rowCount` all the rows. */
export interface ServerPagination {
  pagination: PaginationState
  onPaginationChange: (pagination: PaginationState) => void
  rowCount: number
  /** The rows are still those of the previous page: the next one is loading. */
  loading?: boolean
  /** No page has arrived yet: the table shows placeholder rows. */
  pending?: boolean
}

interface DataTableProps<TData extends RowData> {
  columns: ColumnDef<DataTableFeatures, TData>[]
  data: TData[]
  /** Without it, the table pages `data` in the browser. */
  serverPagination?: ServerPagination
}

export function DataTable<TData extends RowData>({
  columns,
  data,
  serverPagination,
}: DataTableProps<TData>) {
  const table = useTable({
    features: dataTableFeatures,
    data,
    columns,
    initialState: { pagination: firstPage() },
    ...(serverPagination && {
      manualPagination: true,
      rowCount: serverPagination.rowCount,
      state: { pagination: serverPagination.pagination },
      onPaginationChange: (updater) =>
        serverPagination.onPaginationChange(
          typeof updater === "function"
            ? updater(serverPagination.pagination)
            : updater,
        ),
    }),
  })
  const rowCount = serverPagination?.rowCount ?? data.length
  const range = shownRange(table.state.pagination, rowCount)
  const loading = serverPagination?.loading ?? false
  const pending = serverPagination?.pending ?? false

  // A page past the end (after deletions): ask for the last page instead. Only on a count
  // that belongs to the page asked for, not on the previous page kept while it loads.
  const clamped =
    serverPagination && !pending && !loading
      ? clampedPage(serverPagination.pagination, rowCount)
      : undefined
  const onPaginationChange = serverPagination?.onPaginationChange
  useEffect(() => {
    if (clamped && onPaginationChange) onPaginationChange(clamped)
  }, [clamped, onPaginationChange])

  return (
    <div className="flex flex-col gap-4">
      <Table
        aria-busy={loading}
        className={cn("transition-opacity", loading && "opacity-60")}
      >
        <TableHeader>
          {table.getHeaderGroups().map((headerGroup) => (
            <TableRow key={headerGroup.id} className="hover:bg-transparent">
              {headerGroup.headers.map((header) => {
                return (
                  <TableHead key={header.id}>
                    {header.isPlaceholder
                      ? null
                      : flexRender(
                          header.column.columnDef.header,
                          header.getContext(),
                        )}
                  </TableHead>
                )
              })}
            </TableRow>
          ))}
        </TableHeader>
        <TableBody>
          {pending ? (
            <PendingRows columns={columns.length} />
          ) : table.getRowModel().rows.length ? (
            table.getRowModel().rows.map((row) => (
              <TableRow key={row.id}>
                {row.getAllCells().map((cell) => (
                  <TableCell key={cell.id}>
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </TableCell>
                ))}
              </TableRow>
            ))
          ) : (
            <TableRow className="hover:bg-transparent">
              <TableCell
                colSpan={columns.length}
                className="h-32 text-center text-muted-foreground"
              >
                {t("No results found.")}
              </TableCell>
            </TableRow>
          )}
        </TableBody>
      </Table>

      {/* The footer stays while a reader can still choose a smaller page. */}
      {rowCount > PAGE_SIZES[0] && (
        <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4 p-4 border-t bg-muted/20">
          <div className="flex flex-col sm:flex-row sm:items-center gap-4">
            <div className="text-sm text-muted-foreground">
              <Trans
                text={N_("Showing {{from}} to {{to}} of {{total}} entries")}
                values={{ from: range.from, to: range.to }}
                elements={{
                  total: (
                    <span className="font-medium text-foreground">
                      {rowCount}
                    </span>
                  ),
                }}
              />
            </div>
            <div className="flex items-center gap-x-2">
              <p className="text-sm text-muted-foreground">
                {t("Rows per page")}
              </p>
              <Select
                value={`${table.state.pagination.pageSize}`}
                onValueChange={(value) => {
                  table.setPageSize(Number(value))
                }}
              >
                <SelectTrigger className="h-8 w-[70px]">
                  <SelectValue placeholder={table.state.pagination.pageSize} />
                </SelectTrigger>
                <SelectContent side="top">
                  {PAGE_SIZES.map((pageSize) => (
                    <SelectItem key={pageSize} value={`${pageSize}`}>
                      {pageSize}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="flex items-center gap-x-6">
            <div className="flex items-center gap-x-1 text-sm text-muted-foreground">
              {t("Page {{page}} of {{pages}}", {
                page: table.state.pagination.pageIndex + 1,
                pages: table.getPageCount(),
              })}
            </div>

            <div className="flex items-center gap-x-1">
              <Button
                variant="outline"
                size="sm"
                className="h-8 w-8 p-0"
                onClick={() => table.setPageIndex(0)}
                disabled={!table.getCanPreviousPage()}
              >
                <span className="sr-only">{t("Go to first page")}</span>
                <ChevronsLeft className="h-4 w-4" />
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-8 w-8 p-0"
                onClick={() => table.previousPage()}
                disabled={!table.getCanPreviousPage()}
              >
                <span className="sr-only">{t("Go to previous page")}</span>
                <ChevronLeft className="h-4 w-4" />
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-8 w-8 p-0"
                onClick={() => table.nextPage()}
                disabled={!table.getCanNextPage()}
              >
                <span className="sr-only">{t("Go to next page")}</span>
                <ChevronRight className="h-4 w-4" />
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-8 w-8 p-0"
                onClick={() => table.setPageIndex(table.getPageCount() - 1)}
                disabled={!table.getCanNextPage()}
              >
                <span className="sr-only">{t("Go to last page")}</span>
                <ChevronsRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

const PENDING_ROWS = ["first", "second", "third"]

/** Placeholder rows, one bar per column, until the first page arrives. */
function PendingRows({ columns }: { columns: number }) {
  const cells = Array.from(
    { length: columns },
    (_, column) => `column-${column}`,
  )
  return PENDING_ROWS.map((row) => (
    <TableRow key={row} className="hover:bg-transparent">
      {cells.map((cell) => (
        <TableCell key={cell}>
          <Skeleton className="h-4 w-24" />
        </TableCell>
      ))}
    </TableRow>
  ))
}
