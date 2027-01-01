/**
 * Adapts the console's reads to the shared infinite list.
 *
 * @packageDocumentation
 */

import type { PagedResponse } from '@webbpulse/api-client';
import { useState } from 'react';
import type { QueryClient } from './client';
import { decode, nullableString, object, string, type Decoder } from './decode';
import type { QueryAccepted, ResultsPage } from './schemas';

/** The rows read per results page. */
export const RESULTS_PAGE_SIZE = 100;

/**
 * One page of a list and the cursor of the page after it.
 *
 * @template T - The item type.
 */
export interface ListPage<T> {
  /** The page's items. */
  readonly items: readonly T[];
  /** The next page's cursor, or null at the end. */
  readonly nextCursor: string | null;
}

/**
 * Reads the page a cursor names, or the first page for null.
 *
 * @template T - The item type.
 */
export type ReadListPage<T> = (
  cursor: string | null,
  signal: AbortSignal
) => Promise<ListPage<T>>;

/**
 * What the shared infinite list needs to read a console list.
 *
 * @template T - The item type.
 */
export interface ListOptions<T> {
  /** Names the list. */
  readonly queryKey: string[];
  /** Reads one page. */
  readonly fetchPage: (
    cursor: string | undefined,
    context: { readonly signal: AbortSignal }
  ) => Promise<PagedResponse<T>>;
}

let mounts = 0;

/**
 * Numbers a mounted list.
 *
 * @returns A number no other list has had.
 */
function nextMount(): number {
  mounts += 1;
  return mounts;
}

/**
 * Reads one page, going on to the next while a page holds nothing.
 *
 * @param readPage - Reads one page.
 * @param cursor - The page to read, or null for the first.
 * @param signal - Cancels the read.
 * @returns The first page with items, or the last page.
 */
async function readFilledPage<T>(
  readPage: ReadListPage<T>,
  cursor: string | null,
  signal: AbortSignal
): Promise<ListPage<T>> {
  const page = await readPage(cursor, signal);
  return page.items.length === 0 && page.nextCursor !== null
    ? // eslint-disable-next-line webbpulse-perf/no-full-drain -- stops at the first page with items
      readFilledPage(readPage, page.nextCursor, signal)
    : page;
}

/**
 * Builds the options for `useInfiniteList`. The key carries a number of its
 * own for each mount, so rows held in the shared cache are never drawn for
 * another session or org, and coming back to a list never reruns every query
 * page behind it. Pages that arrive empty with more to come are read through.
 *
 * @param key - The org and every input the reader closes over.
 * @param readPage - Reads one page.
 * @returns The list's key and page reader. The API sends no totals, so the
 *   count is left unknown.
 */
export function useListOptions<T>(
  key: readonly string[],
  readPage: ReadListPage<T>
): ListOptions<T> {
  const [mount] = useState(nextMount);
  return {
    queryKey: [`list-${String(mount)}`, ...key],
    fetchPage: async (cursor, { signal }) => {
      const page = await readFilledPage(readPage, cursor ?? null, signal);
      return {
        items: [...page.items],
        next_cursor: page.nextCursor,
        total: null,
        total_is_lower_bound: false,
      };
    },
  };
}

/** Where a query's results were read up to. */
interface QueryCursor {
  /** The query. */
  readonly queryId: string;
  /** The page to read next. */
  readonly pageToken: string | null;
}

/** Decodes a {@link QueryCursor}. */
const queryCursorDecoder: Decoder<QueryCursor> = object((field) => ({
  queryId: field('queryId', string),
  pageToken: field('pageToken', nullableString),
}));

/**
 * Starts a query and waits for its results.
 *
 * @param client - The query client.
 * @param start - Starts the query.
 * @param signal - Cancels the wait.
 * @returns The finished query's id.
 */
export async function runQuery(
  client: QueryClient,
  start: (signal: AbortSignal) => Promise<QueryAccepted>,
  signal: AbortSignal
): Promise<string> {
  const { queryId } = await start(signal);
  await client.waitForQuery(queryId, signal);
  return queryId;
}

/**
 * Reads a query's results as a list: the first page runs the query, and each
 * cursor names the query and the page to read from it.
 *
 * @param client - The query client.
 * @param start - Starts the query.
 * @param readResults - Reads one results page.
 * @returns The page reader.
 */
export function queryPages<T>(
  client: QueryClient,
  start: (signal: AbortSignal) => Promise<QueryAccepted>,
  readResults: (
    queryId: string,
    pageToken: string | null,
    pageSize: number,
    signal: AbortSignal
  ) => Promise<ResultsPage<T>>
): ReadListPage<T> {
  return async (cursor, signal) => {
    const { queryId, pageToken } =
      cursor === null
        ? { queryId: await runQuery(client, start, signal), pageToken: null }
        : decode(queryCursorDecoder, JSON.parse(cursor));
    const page = await readResults(
      queryId,
      pageToken,
      RESULTS_PAGE_SIZE,
      signal
    );
    return {
      items: page.items,
      nextCursor:
        page.nextPageToken === null
          ? null
          : JSON.stringify({ queryId, pageToken: page.nextPageToken }),
    };
  };
}
