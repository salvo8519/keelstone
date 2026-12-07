// Keelstone: the pages of a table, shared by tables paginated in the browser and by the API.
// The API pages in two ways: fastapi-pagination (`page` from 1, `size`), as GET /users, and
// `skip` and `limit`, as the members of an organization; both serve at most 100 rows a page.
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

export interface OffsetQuery {
  skip: number
  limit: number
}

/** The query parameters of the page shown, for an API paged by `skip` and `limit`. */
export function offsetQuery({
  pageIndex,
  pageSize,
}: PaginationState): OffsetQuery {
  return { skip: pageIndex * pageSize, limit: pageSize }
}

/** The index of the last page of `total` rows: 0 when there is none. */
export function lastPageIndex(total: number, pageSize: number): number {
  return Math.max(Math.ceil(total / pageSize) - 1, 0)
}

/**
 * The page to show instead of `pagination` when it is past the end of `total` rows (after
 * deletions, or another organization): the last page. `undefined` when it is within them.
 */
export function clampedPage(
  pagination: PaginationState,
  total: number,
): PaginationState | undefined {
  const last = lastPageIndex(total, pagination.pageSize)
  return pagination.pageIndex > last
    ? { ...pagination, pageIndex: last }
    : undefined
}

/**
 * The positions, counted from 1, of the first and the last row of the page among `total`. A
 * page past the end counts as the last page, so the range never runs backwards.
 */
export function shownRange(
  pagination: PaginationState,
  total: number,
): { from: number; to: number } {
  if (total === 0) return { from: 0, to: 0 }
  const { pageIndex, pageSize } = clampedPage(pagination, total) ?? pagination
  return {
    from: pageIndex * pageSize + 1,
    to: Math.min((pageIndex + 1) * pageSize, total),
  }
}
