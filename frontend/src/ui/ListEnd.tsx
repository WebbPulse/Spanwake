/**
 * The parts every infinitely scrolled list shares.
 *
 * @packageDocumentation
 */

import { formatCount } from '@webbpulse/api-client';
import type { InfiniteListResult } from '@webbpulse/api-client/react';
import { useFailure } from './loadSource';
import { RequestError } from './RequestError';
import { Loading } from './Status';

/** Props for {@link ListEnd}. */
export interface ListEndProps {
  /** The list. */
  readonly list: InfiniteListResult<unknown>;
  /** What the next page holds, such as `more logs`. */
  readonly label: string;
}

/**
 * Ends a list: reads the next page as it comes near the view, shows that page
 * loading, and offers a retry when it fails. Draws nothing at the end.
 *
 * @param props - The list and what it holds.
 * @returns The end of the list, or null when every page was read.
 */
export function ListEnd({ list, label }: ListEndProps) {
  const failure = useFailure(list.error);
  if (failure !== null) {
    return <RequestError failure={failure} onRetry={list.retry} />;
  }
  if (!list.hasMore) {
    return null;
  }
  return (
    <div ref={list.sentinelRef} className="sw-list-end" data-testid="list-end">
      {list.isFetchingNext && <Loading label={`Loading ${label}`} />}
    </div>
  );
}

/** Props for {@link ListTotal}. */
export interface ListTotalProps {
  /** The list. */
  readonly list: InfiniteListResult<unknown>;
  /** The noun for one item. */
  readonly one: string;
  /** The noun for any other number of items. */
  readonly many: string;
}

/**
 * Counts a list: the exact number once every page was read or the server sent
 * a total, and a lower bound such as `100+` until then.
 *
 * @param props - The list and its nouns.
 * @returns The count.
 */
export function ListTotal({ list, one, many }: ListTotalProps) {
  const count = formatCount(list);
  return (
    <p className="sw-muted">
      {count} {count === '1' ? one : many}
    </p>
  );
}
