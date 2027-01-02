/**
 * Reads an org's error groups a page at a time, keeping the API's total and
 * folding in state changes made here.
 *
 * @packageDocumentation
 */

import { useCallback, useMemo, useState } from 'react';
import type { ApiFailure } from '../api/failure';
import { usePagedQuery, type PagedSource } from '../api/hooks';
import { useErrorGroupsClient } from './context';
import type { ErrorSearchState } from './filters';
import type { ErrorGroup, ErrorGroupPage } from './schemas';

/** The groups read so far. */
export interface LoadedGroups {
  /** The groups that match, in the API's order. */
  readonly groups: readonly ErrorGroup[];
  /** How many match in all, or null when the API did not say. */
  readonly total: number | null;
  /** Whether more match than were counted. */
  readonly totalIsLowerBound: boolean;
  /** Whether another page is left. */
  readonly hasMore: boolean;
  /** Whether that page is being read. */
  readonly loadingMore: boolean;
  /** Why reading it failed, or null. */
  readonly moreError: ApiFailure | null;
}

/** The state of the error list. */
export type ErrorGroupsState =
  | { readonly status: 'loading' }
  | {
      readonly status: 'error';
      readonly failure: ApiFailure;
      readonly retry: () => void;
    }
  | ({ readonly status: 'ready' } & LoadedGroups);

/** The error list and what can be done to it. */
export interface ErrorGroups {
  /** The list. */
  readonly state: ErrorGroupsState;
  /** Reads the next page. */
  readonly loadMore: () => void;
  /** Replaces listed groups with newer copies of them. */
  readonly replace: (changed: readonly ErrorGroup[]) => void;
}

/**
 * Folds changed groups into the pages read. A changed group that no longer
 * matches the state filter leaves the list and its total, and a group the API
 * repeated on a later page is listed once.
 *
 * @param pages - The pages, in order.
 * @param changes - Changed groups by id.
 * @param search - The search the pages match.
 * @returns The groups and their total.
 */
function foldPages(
  pages: readonly ErrorGroupPage[],
  changes: ReadonlyMap<string, ErrorGroup>,
  search: ErrorSearchState
): Pick<LoadedGroups, 'groups' | 'total' | 'totalIsLowerBound'> {
  const listed = new Map<string, ErrorGroup>();
  for (const group of pages.flatMap((page) => page.items)) {
    listed.set(group.groupId, changes.get(group.groupId) ?? group);
  }
  const groups = [...listed.values()].filter(
    (group) => search.state === null || group.state === search.state
  );
  const left = listed.size - groups.length;
  const [first] = pages;
  const total = first?.total ?? null;
  return {
    groups,
    total: total === null ? null : Math.max(total - left, groups.length),
    totalIsLowerBound: first?.totalIsLowerBound ?? false,
  };
}

/**
 * Reads the groups that match a search, a page at a time.
 *
 * @param orgId - The org.
 * @param search - The search. Memoize it: a new object reads the list again.
 * @returns The list, its page loader and the way to fold in changes.
 */
export function useErrorGroups(
  orgId: string,
  search: ErrorSearchState
): ErrorGroups {
  const client = useErrorGroupsClient();
  const [changes, setChanges] = useState<ReadonlyMap<string, ErrorGroup>>(
    () => new Map()
  );
  const source = useMemo<PagedSource<ErrorGroupPage>>(
    () => ({
      start: () => Promise.resolve('error-groups'),
      readPage: async (_listing, cursor, signal) => {
        const page = await client.listGroups(orgId, search, cursor, signal);
        return { items: [page], nextPageToken: page.nextCursor };
      },
    }),
    [client, orgId, search]
  );
  const [paged, loadMore] = usePagedQuery(source);
  const replace = useCallback((changed: readonly ErrorGroup[]) => {
    setChanges(
      (current) =>
        new Map([
          ...current,
          ...changed.map((group) => [group.groupId, group] as const),
        ])
    );
  }, []);
  const state = useMemo<ErrorGroupsState>(() => {
    switch (paged.status) {
      case 'idle':
      case 'loading':
        return { status: 'loading' };
      case 'error':
        return {
          status: 'error',
          failure: paged.failure,
          retry: paged.retry,
        };
      case 'ready':
        return {
          status: 'ready',
          ...foldPages(paged.items, changes, search),
          hasMore: paged.hasMore,
          loadingMore: paged.loadingMore,
          moreError: paged.moreError,
        };
    }
  }, [paged, changes, search]);
  return { state, loadMore, replace };
}
