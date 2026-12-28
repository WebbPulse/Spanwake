import { describe, expect, it, vi } from 'vitest';
import type { LogSearchBody, QueryClient } from '../api/client';
import type { LogEntry } from '../api/schemas';
import { accepted, BASE_NANO, makeClient, makeLog } from '../test/fixtures';
import { logPages } from './logPages';

const MS = 1e6;
const START_MS = BASE_NANO / MS - 60_000;
const END_MS = BASE_NANO / MS + 1000;
const BODY: LogSearchBody = {
  time_range: {
    start: new Date(START_MS).toISOString(),
    end: new Date(END_MS).toISOString(),
  },
  filter: { services: [], environments: [], severities: [], text: null },
  limit: 3,
};

/**
 * Builds a record a number of nanoseconds before the base instant.
 *
 * @param body - Its message.
 * @param ageNs - Its age.
 * @returns The record.
 */
function logAt(body: string, ageNs: number): LogEntry {
  return makeLog({ body, timestampUnixNano: BASE_NANO - ageNs });
}

/**
 * Builds a client that searches stored records as the API does: newest first,
 * the end exclusive, at most `limit` rows, in pages.
 *
 * @param records - The stored records, newest first.
 * @param pageSize - The rows in a results page.
 * @returns The client.
 */
function storeClient(
  records: readonly LogEntry[],
  pageSize: number
): QueryClient {
  const queries = new Map<string, readonly LogEntry[]>();
  return makeClient({
    startLogSearch: vi.fn((body: LogSearchBody) => {
      const id = `q${String(queries.size + 1)}`;
      const start = Date.parse(body.time_range.start) * MS;
      const end = Date.parse(body.time_range.end) * MS;
      queries.set(
        id,
        records
          .filter(({ timestampUnixNano: at }) => at >= start && at < end)
          .slice(0, body.limit)
      );
      return Promise.resolve(accepted(id));
    }),
    readLogPage: vi.fn((queryId: string, token: string | null) => {
      const rows = queries.get(queryId) ?? [];
      const from = Number(token ?? 0);
      const next = from + pageSize;
      return Promise.resolve({
        items: rows.slice(from, next),
        nextPageToken: next < rows.length ? String(next) : null,
      });
    }),
  });
}

/**
 * Reads a search to its end.
 *
 * @param client - The client.
 * @returns Every message listed, in order.
 */
async function listAll(client: QueryClient): Promise<readonly string[]> {
  const read = logPages(client, BODY);
  const { signal } = new AbortController();
  const bodies: string[] = [];
  let cursor: string | null = null;
  do {
    const page = await read(cursor, signal);
    bodies.push(...page.items.map((entry) => entry.body));
    cursor = page.nextCursor;
  } while (cursor !== null);
  return bodies;
}

describe('logPages', () => {
  it('stops after one query that returned fewer rows than its limit', async () => {
    const client = storeClient([logAt('a', 0), logAt('b', MS)], 1);

    expect(await listAll(client)).toEqual(['a', 'b']);
    expect(client.startLogSearch).toHaveBeenCalledTimes(1);
    expect(client.startLogSearch).toHaveBeenCalledWith(
      BODY,
      expect.any(AbortSignal)
    );
  });

  it.each([1, 2, 3])(
    'lists every record past the query limit once, %i to a page',
    async (pageSize) => {
      const names = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'];
      const client = storeClient(
        names.map((name, index) => logAt(name, index * 5 * MS)),
        pageSize
      );

      expect(await listAll(client)).toEqual(names);
    }
  );

  it('neither repeats nor drops records that share the boundary millisecond', async () => {
    const records = [
      logAt('a', 0),
      logAt('b', 5 * MS + 100),
      logAt('c', 5 * MS + 200),
      logAt('d', 5 * MS + 300),
      logAt('e', 9 * MS),
    ];

    expect(await listAll(storeClient(records, 2))).toEqual([
      'a',
      'b',
      'c',
      'd',
      'e',
    ]);
  });

  it('keeps identical records apart', async () => {
    const records = [
      logAt('a', 0),
      logAt('same', 5 * MS),
      logAt('same', 5 * MS),
      logAt('same', 5 * MS),
      logAt('z', 9 * MS),
    ];

    expect(await listAll(storeClient(records, 3))).toEqual([
      'a',
      'same',
      'same',
      'same',
      'z',
    ]);
  });

  it('goes on to older records when one millisecond fills a query', async () => {
    const records = [
      ...['a', 'b', 'c', 'd'].map((name, index) => logAt(name, 100 + index)),
      logAt('older', 9 * MS),
    ];

    const listed = await listAll(storeClient(records, 3));

    expect(listed.slice(0, 3)).toEqual(['a', 'b', 'c']);
    expect(listed.at(-1)).toBe('older');
  });
});
