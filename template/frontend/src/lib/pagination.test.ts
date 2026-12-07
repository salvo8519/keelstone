// Keelstone: unit tests of the pages asked of the API (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import {
  DEFAULT_PAGE_SIZE,
  firstPage,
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

  test("shows nothing when there is no row", () => {
    assert.deepEqual(shownRange({ pageIndex: 0, pageSize: 10 }, 0), {
      from: 0,
      to: 0,
    })
  })
})
