/**
 * Adapts a cursor listing to the console's paged list hook.
 *
 * @packageDocumentation
 */

import type { PagedSource } from '../api/hooks';
import type { CursorPage } from './schemas';

/**
 * Wraps a cursor listing as a paged source. A cursor listing has no query to
 * start, so the source starts at once and reads pages by cursor.
 *
 * @template T - The item type.
 * @param generation - Bumped to read the listing again after a change.
 * @param readPage - Reads the page after a cursor, or the first for null.
 * @returns The paged source.
 */
export function cursorSource<T>(
  generation: number,
  readPage: (
    cursor: string | null,
    signal: AbortSignal
  ) => Promise<CursorPage<T>>
): PagedSource<T> {
  return {
    start: () => Promise.resolve(`listing-${String(generation)}`),
    readPage: async (_listing, cursor, signal) => {
      const page = await readPage(cursor, signal);
      return { items: page.items, nextPageToken: page.nextCursor };
    },
  };
}
