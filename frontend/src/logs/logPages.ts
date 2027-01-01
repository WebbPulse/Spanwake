/**
 * Reads a log search page by page past the row limit of a single query.
 *
 * @packageDocumentation
 */

import type { LogSearchBody, QueryClient } from '../api/client';
import {
  array,
  decode,
  nullableString,
  number,
  object,
  string,
  type Decoder,
} from '../api/decode';
import { RESULTS_PAGE_SIZE, runQuery, type ReadListPage } from '../api/lists';
import type { LogEntry } from '../api/schemas';

/** The nanoseconds in a millisecond, the API's time range precision. */
const MS_NS = 1e6;

/** A listed record near the oldest one, kept so it is not listed twice. */
interface ListedRecord {
  /** When it happened, in Unix nanoseconds. */
  readonly nano: number;
  /** Its whole content. */
  readonly content: string;
}

/** Where a log search was read up to. */
interface LogCursor {
  /** The running query, or null to start one that ends at `end`. */
  readonly queryId: string | null;
  /** The page to read from it. */
  readonly pageToken: string | null;
  /** The query's exclusive end. */
  readonly end: string;
  /** How many rows the query has returned. */
  readonly rowsRead: number;
  /** The records listed in the oldest millisecond read. */
  readonly oldest: readonly ListedRecord[];
  /** Records an earlier query listed that this one returns again. */
  readonly skip: readonly string[];
}

/** Decodes a {@link LogCursor}. */
const logCursorDecoder: Decoder<LogCursor> = object((field) => ({
  queryId: field('queryId', nullableString),
  pageToken: field('pageToken', nullableString),
  end: field('end', string),
  rowsRead: field('rowsRead', number),
  oldest: field(
    'oldest',
    array(
      object((record) => ({
        nano: record('nano', number),
        content: record('content', string),
      }))
    )
  ),
  skip: field('skip', array(string)),
}));

/**
 * Finds the millisecond the oldest listed record falls in.
 *
 * @param records - The records, newest first.
 * @returns The Unix millisecond, or null without records.
 */
function oldestMs(records: readonly ListedRecord[]): number | null {
  const last = records.at(-1);
  return last === undefined ? null : Math.floor(last.nano / MS_NS);
}

/**
 * Keeps the records a query ending just after the oldest millisecond would
 * return again.
 *
 * @param records - The records, newest first.
 * @returns The records in that millisecond, its end included because
 *   nanosecond times are rounded.
 */
function inOldestMs(records: readonly ListedRecord[]): readonly ListedRecord[] {
  const ms = oldestMs(records);
  return ms === null
    ? []
    : records.filter((record) => record.nano <= (ms + 1) * MS_NS);
}

/**
 * Works out where to read after a query returned its last page.
 *
 * @param body - The search.
 * @param read - The cursor state after that page.
 * @returns The state that starts the next query, or null when the search has
 *   no more rows. When one millisecond fills a whole query, reading goes on
 *   from before it.
 */
function afterQuery(body: LogSearchBody, read: LogCursor): LogCursor | null {
  const ms = oldestMs(read.oldest);
  if (ms === null || read.rowsRead < body.limit) {
    return null;
  }
  const stuck = ms + 1 >= Date.parse(read.end);
  const endMs = stuck ? ms : ms + 1;
  if (endMs <= Date.parse(body.time_range.start)) {
    return null;
  }
  return {
    queryId: null,
    pageToken: null,
    end: new Date(endMs).toISOString(),
    rowsRead: 0,
    oldest: read.oldest,
    skip: stuck ? [] : read.oldest.map((record) => record.content),
  };
}

/**
 * Lists every record a search matches, newest first. A query returns at most
 * the search's `limit` rows, so when one is used up the next covers the range
 * before its oldest row. The boundary millisecond is read again, less the
 * records already listed from it.
 *
 * @param client - The query client.
 * @param body - The search.
 * @returns The page reader.
 */
export function logPages(
  client: QueryClient,
  body: LogSearchBody
): ReadListPage<LogEntry> {
  const first: LogCursor = {
    queryId: null,
    pageToken: null,
    end: body.time_range.end,
    rowsRead: 0,
    oldest: [],
    skip: [],
  };
  return async (cursor, signal) => {
    const from =
      cursor === null ? first : decode(logCursorDecoder, JSON.parse(cursor));
    const queryId =
      from.queryId ??
      (await runQuery(
        client,
        (startSignal) =>
          client.startLogSearch(
            { ...body, time_range: { ...body.time_range, end: from.end } },
            startSignal
          ),
        signal
      ));
    const page = await client.readLogPage(
      queryId,
      from.pageToken,
      RESULTS_PAGE_SIZE,
      signal
    );
    const skip = [...from.skip];
    const listed: ListedRecord[] = [];
    const items = page.items.filter((entry) => {
      const content = JSON.stringify(entry);
      const repeat = skip.indexOf(content);
      if (repeat !== -1) {
        skip.splice(repeat, 1);
        return false;
      }
      listed.push({ nano: entry.timestampUnixNano, content });
      return true;
    });
    const read: LogCursor = {
      queryId,
      pageToken: page.nextPageToken,
      end: from.end,
      rowsRead: from.rowsRead + page.items.length,
      oldest: inOldestMs([...from.oldest, ...listed]),
      skip,
    };
    const next = page.nextPageToken === null ? afterQuery(body, read) : read;
    return {
      items,
      nextCursor: next === null ? null : JSON.stringify(next),
    };
  };
}
