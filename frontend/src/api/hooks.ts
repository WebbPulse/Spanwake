/**
 * React hooks that run query API work and expose its loading state.
 *
 * @packageDocumentation
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react';
import { describeError, type QueryClient } from './client';
import type { ResultsPage } from './schemas';

/** Carries the console's query client to the views. */
export const QueryClientContext = createContext<QueryClient | null>(null);

/**
 * Reads the query client the console was given.
 *
 * @returns The client.
 * @throws Error when no {@link QueryClientContext} value is above the caller.
 */
export function useQueryClient(): QueryClient {
  const client = useContext(QueryClientContext);
  if (client === null) {
    throw new Error('useQueryClient needs a QueryClientContext above it.');
  }
  return client;
}

/**
 * The state of one piece of async work.
 *
 * @template T - The value it produces.
 */
export type AsyncState<T> =
  | { readonly status: 'idle' }
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly message: string }
  | { readonly status: 'ready'; readonly value: T };

/** Async work that can be cancelled. */
export type AsyncTask<T> = (signal: AbortSignal) => Promise<T>;

type Settled<T> =
  | {
      readonly task: AsyncTask<T>;
      readonly status: 'error';
      readonly message: string;
    }
  | {
      readonly task: AsyncTask<T>;
      readonly status: 'ready';
      readonly value: T;
    };

/**
 * Runs a task whenever its identity changes and reports its state. Memoize
 * the task so it changes only when its inputs do.
 *
 * @param task - The work to run, or null to run nothing.
 * @returns Idle without a task, loading until it settles, then its outcome.
 */
export function useAsyncResult<T>(task: AsyncTask<T> | null): AsyncState<T> {
  const [settled, setSettled] = useState<Settled<T> | null>(null);

  useEffect(() => {
    if (task === null) {
      return undefined;
    }
    const controller = new AbortController();
    task(controller.signal).then(
      (value) => {
        if (!controller.signal.aborted) {
          setSettled({ task, status: 'ready', value });
        }
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setSettled({ task, status: 'error', message: describeError(error) });
        }
      }
    );
    return () => {
      controller.abort();
    };
  }, [task]);

  if (task === null) {
    return { status: 'idle' };
  }
  if (settled?.task !== task) {
    return { status: 'loading' };
  }
  return settled.status === 'ready'
    ? { status: 'ready', value: settled.value }
    : { status: 'error', message: settled.message };
}

/**
 * A query whose results are read a page at a time.
 *
 * @template T - The item type.
 */
export interface PagedSource<T> {
  /** Starts the query and waits for it, returning its id. */
  start(signal: AbortSignal): Promise<string>;
  /** Reads one page of its results. */
  readPage(
    queryId: string,
    pageToken: string | null,
    signal: AbortSignal
  ): Promise<ResultsPage<T>>;
}

/**
 * The state of a paged list.
 *
 * @template T - The item type.
 */
export type PagedState<T> =
  | { readonly status: 'idle' }
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly message: string }
  | {
      readonly status: 'ready';
      readonly items: readonly T[];
      readonly hasMore: boolean;
      readonly loadingMore: boolean;
      readonly moreError: string | null;
    };

type PagedSettled<T> =
  | {
      readonly source: PagedSource<T>;
      readonly kind: 'failed';
      readonly message: string;
    }
  | {
      readonly source: PagedSource<T>;
      readonly kind: 'loaded';
      readonly queryId: string;
      readonly items: readonly T[];
      readonly nextToken: string | null;
      readonly loadingMore: boolean;
      readonly moreError: string | null;
    };

/**
 * Runs a paged query whenever its source changes and loads further pages on
 * request. Memoize the source so it changes only when its inputs do.
 *
 * @param source - The query, or null to run nothing.
 * @returns The list state and a function that loads the next page.
 */
export function usePagedQuery<T>(
  source: PagedSource<T> | null
): readonly [PagedState<T>, () => void] {
  const [settled, setSettled] = useState<PagedSettled<T> | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (source === null) {
      return undefined;
    }
    const controller = new AbortController();
    controllerRef.current = controller;
    const { signal } = controller;
    source
      .start(signal)
      .then(async (queryId) => {
        const page = await source.readPage(queryId, null, signal);
        if (!signal.aborted) {
          setSettled({
            source,
            kind: 'loaded',
            queryId,
            items: page.items,
            nextToken: page.nextPageToken,
            loadingMore: false,
            moreError: null,
          });
        }
      })
      .catch((error: unknown) => {
        if (!signal.aborted) {
          setSettled({ source, kind: 'failed', message: describeError(error) });
        }
      });
    return () => {
      controller.abort();
    };
  }, [source]);

  const loadMore = useCallback(() => {
    const controller = controllerRef.current;
    if (
      settled?.kind !== 'loaded' ||
      settled.source !== source ||
      settled.nextToken === null ||
      settled.loadingMore ||
      controller === null
    ) {
      return;
    }
    const current = settled;
    const { signal } = controller;
    setSettled({ ...current, loadingMore: true, moreError: null });
    current.source.readPage(current.queryId, current.nextToken, signal).then(
      (page) => {
        if (!signal.aborted) {
          setSettled({
            ...current,
            items: [...current.items, ...page.items],
            nextToken: page.nextPageToken,
            loadingMore: false,
            moreError: null,
          });
        }
      },
      (error: unknown) => {
        if (!signal.aborted) {
          setSettled({
            ...current,
            loadingMore: false,
            moreError: describeError(error),
          });
        }
      }
    );
  }, [settled, source]);

  if (source === null) {
    return [{ status: 'idle' }, loadMore];
  }
  if (settled?.source !== source) {
    return [{ status: 'loading' }, loadMore];
  }
  if (settled.kind === 'failed') {
    return [{ status: 'error', message: settled.message }, loadMore];
  }
  return [
    {
      status: 'ready',
      items: settled.items,
      hasMore: settled.nextToken !== null,
      loadingMore: settled.loadingMore,
      moreError: settled.moreError,
    },
    loadMore,
  ];
}
