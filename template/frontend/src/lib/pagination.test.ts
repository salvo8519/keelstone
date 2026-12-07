// Keelstone: unit tests of the pages asked of the API (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import {
  clampedPage,
  DEFAULT_PAGE_SIZE,
  firstPage,
  lastPageIndex,
  offsetQuery,
  PAGE_SIZES,
  pageQuery,
  shownRange,
} from "./pagination.ts"

describe("pageQuery", () => {
  test("asks the API for the page shown, counted from 1", () => {
    assert.deepEqual(pageQuery({ pageIndex: 0, pageSize: 10 }), {
      page: 1,
      size: 10,
    })
    assert.deepEqual(pageQuery({ pageIndex: 3, pageSize: 25 }), {
      page: 4,
      size: 25,
    })
  })

  test("never asks for more than the API serves in a page", () => {
    for (const size of PAGE_SIZES) assert.ok(size <= 100)
  })
})

describe("offsetQuery", () => {
  test("skips the rows of the pages before the one shown", () => {
    assert.deepEqual(offsetQuery({ pageIndex: 0, pageSize: 10 }), {
      skip: 0,
      limit: 10,
    })
    assert.deepEqual(offsetQuery({ pageIndex: 2, pageSize: 25 }), {
      skip: 50,
      limit: 25,
    })
  })
})

describe("firstPage", () => {
  test("starts at the first page with the default size", () => {
    assert.deepEqual(firstPage(), {
      pageIndex: 0,
      pageSize: DEFAULT_PAGE_SIZE,
    })
    assert.ok(PAGE_SIZES.includes(DEFAULT_PAGE_SIZE))
  })
})

describe("shownRange", () => {
  test("counts the rows of the page among all the rows", () => {
    assert.deepEqual(shownRange({ pageIndex: 0, pageSize: 10 }, 250), {
      from: 1,
      to: 10,
    })
    assert.deepEqual(shownRange({ pageIndex: 24, pageSize: 10 }, 250), {
      from: 241,
      to: 250,
    })
  })

  test("ends at the last row on a partial last page", () => {
    assert.deepEqual(shownRange({ pageIndex: 2, pageSize: 25 }, 61), {
      from: 51,
      to: 61,
    })
  })

  test("never runs backwards on a page past the end", () => {
    assert.deepEqual(shownRange({ pageIndex: 2, pageSize: 10 }, 20), {
      from: 11,
      to: 20,
    })
  })

  test("shows nothing when there is no row", () => {
    assert.deepEqual(shownRange({ pageIndex: 0, pageSize: 10 }, 0), {
      from: 0,
      to: 0,
    })
  })
})

describe("clampedPage", () => {
  test("moves a page past the end to the last page", () => {
    assert.deepEqual(clampedPage({ pageIndex: 4, pageSize: 10 }, 21), {
      pageIndex: 2,
      pageSize: 10,
    })
  })

  test("moves to the first page when no row is left", () => {
    assert.deepEqual(clampedPage({ pageIndex: 3, pageSize: 10 }, 0), {
      pageIndex: 0,
      pageSize: 10,
    })
  })

  test("leaves a page within the rows alone", () => {
    assert.equal(clampedPage({ pageIndex: 2, pageSize: 10 }, 21), undefined)
    assert.equal(clampedPage({ pageIndex: 0, pageSize: 10 }, 0), undefined)
  })
})

describe("lastPageIndex", () => {
  test("counts a partial last page", () => {
    assert.equal(lastPageIndex(21, 10), 2)
    assert.equal(lastPageIndex(20, 10), 1)
    assert.equal(lastPageIndex(0, 10), 0)
  })
})
