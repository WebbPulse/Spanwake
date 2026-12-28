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
  useState,
} from 'react';
import type { QueryClient } from './client';
import { classifyFailure, type ApiFailure } from './failure';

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
  | {
      readonly status: 'error';
      readonly message: string;
      readonly failure: ApiFailure;
      readonly retry: () => void;
    }
  | { readonly status: 'ready'; readonly value: T };

/** Async work that can be cancelled. */
export type AsyncTask<T> = (signal: AbortSignal) => Promise<T>;

type Settled<T> =
  | {
      readonly task: AsyncTask<T>;
      readonly attempt: number;
      readonly status: 'error';
      readonly failure: ApiFailure;
    }
  | {
      readonly task: AsyncTask<T>;
      readonly attempt: number;
      readonly status: 'ready';
      readonly value: T;
    };

/**
 * Runs a task whenever its identity changes and reports its state. Memoize
 * the task so it changes only when its inputs do.
 *
 * @param task - The work to run, or null to run nothing.
 * @returns Idle without a task, loading until it settles, then its outcome. A
 *   failure carries a function that runs the task again.
 */
export function useAsyncResult<T>(task: AsyncTask<T> | null): AsyncState<T> {
  const [settled, setSettled] = useState<Settled<T> | null>(null);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => {
    setAttempt((current) => current + 1);
  }, []);

  useEffect(() => {
    if (task === null) {
      return undefined;
    }
    const controller = new AbortController();
    task(controller.signal).then(
      (value) => {
        if (!controller.signal.aborted) {
          setSettled({ task, attempt, status: 'ready', value });
        }
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setSettled({
            task,
            attempt,
            status: 'error',
            failure: classifyFailure(error),
          });
        }
      }
    );
    return () => {
      controller.abort();
    };
  }, [task, attempt]);

  if (task === null) {
    return { status: 'idle' };
  }
  if (settled?.task !== task || settled.attempt !== attempt) {
    return { status: 'loading' };
  }
  return settled.status === 'ready'
    ? { status: 'ready', value: settled.value }
    : {
        status: 'error',
        message: settled.failure.message,
        failure: settled.failure,
        retry,
      };
}
