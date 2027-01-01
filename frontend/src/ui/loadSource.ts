/**
 * Adapts the console's reads to the one source shape `LoadView` shows.
 *
 * @packageDocumentation
 */

import type { InfiniteListResult } from '@webbpulse/api-client/react';
import { useMemo } from 'react';
import { classifyFailure, type ApiFailure } from '../api/failure';
import type { AsyncState } from '../api/hooks';

/**
 * A read reduced to what `LoadView` needs.
 *
 * @template D - The value it produces.
 */
export interface LoadViewSource<D> {
  /** True until the first value or failure arrives. */
  readonly isPending: boolean;
  /** The value, or null before it arrives. */
  readonly data: D | null;
  /** Why the read failed, or null. */
  readonly failure: ApiFailure | null;
  /** Runs the read again. */
  readonly retry: () => void;
}

/**
 * Does nothing, for reads that have not failed.
 *
 * @returns Nothing.
 */
function noRetry(): void {
  return undefined;
}

/**
 * Adapts a task's state for `LoadView`.
 *
 * @param state - The task's state.
 * @param select - Derives the value to show from the task's value.
 * @returns The source.
 */
export function asyncSource<T, D>(
  state: AsyncState<T>,
  select: (value: T) => D
): LoadViewSource<D> {
  return {
    isPending: state.status === 'idle' || state.status === 'loading',
    data: state.status === 'ready' ? select(state.value) : null,
    failure: state.status === 'error' ? state.failure : null,
    retry: state.status === 'error' ? state.retry : noRetry,
  };
}

/**
 * Sorts a list's last error, keeping its identity while the error stands.
 *
 * @param error - The error, or null.
 * @returns The failure, or null.
 */
export function useFailure(error: unknown): ApiFailure | null {
  return useMemo(
    () => (error === null ? null : classifyFailure(error)),
    [error]
  );
}

/**
 * Adapts an infinite list for `LoadView`: it is pending until page one
 * settles, and a later page's failure does not hide the rows already read.
 *
 * @param list - The list.
 * @returns The source.
 */
export function useListSource<T>(
  list: InfiniteListResult<T>
): LoadViewSource<readonly T[]> {
  const { items, error, retry } = list;
  const failure = useFailure(error);
  return {
    isPending: items === null && failure === null,
    data: items,
    failure: items === null ? failure : null,
    retry,
  };
}
