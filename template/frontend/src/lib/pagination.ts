// Keelstone: the pages of a table, shared by tables paginated in the browser and by the API.
// The API pages with fastapi-pagination: `page` counts from 1, `size` is at most 100.
import type { PaginationState } from "@tanstack/react-table"

export type { PaginationState }

/** The page sizes a reader can choose; each is within the largest page the API serves. */
export const PAGE_SIZES = [5, 10, 25, 50] as const

export const DEFAULT_PAGE_SIZE = 10

export interface PageQuery {
  page: number
  size: number
}

export function firstPage(): PaginationState {
  return { pageIndex: 0, pageSize: DEFAULT_PAGE_SIZE }
}

/** The query parameters of the page shown (the table counts pages from 0, the API from 1). */
export function pageQuery({ pageIndex, pageSize }: PaginationState): PageQuery {
  return { page: pageIndex + 1, size: pageSize }
}

/** The positions, counted from 1, of the first and the last row of the page among `total`. */
export function shownRange(
  { pageIndex, pageSize }: PaginationState,
  total: number,
): { from: number; to: number } {
  if (total === 0) return { from: 0, to: 0 }
  return {
    from: pageIndex * pageSize + 1,
    to: Math.min((pageIndex + 1) * pageSize, total),
  }
}
