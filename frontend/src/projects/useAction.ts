/**
 * Runs one user-triggered API call at a time and reports whether it is in
 * flight or failed.
 *
 * @packageDocumentation
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { classifyFailure } from '../api/failure';

/** The state of a user action. */
export interface ActionState {
  /** True while the call is in flight. */
  readonly pending: boolean;
  /** Why the last call failed, or null. */
  readonly error: string | null;
  /** Starts a call unless one is already in flight. */
  readonly run: (work: (signal: AbortSignal) => Promise<void>) => void;
  /** Clears the last failure. */
  readonly reset: () => void;
}

/**
 * Tracks a user action, cancelling it if the component unmounts.
 *
 * @returns The action's state and its runner.
 */
export function useAction(): ActionState {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      controller.current?.abort();
    },
    []
  );

  const run = useCallback((work: (signal: AbortSignal) => Promise<void>) => {
    if (controller.current !== null) {
      return;
    }
    const current = new AbortController();
    controller.current = current;
    setPending(true);
    setError(null);
    work(current.signal).then(
      () => {
        if (!current.signal.aborted) {
          controller.current = null;
          setPending(false);
        }
      },
      (failure: unknown) => {
        if (!current.signal.aborted) {
          controller.current = null;
          setPending(false);
          setError(classifyFailure(failure).message);
        }
      }
    );
  }, []);

  const reset = useCallback(() => {
    setError(null);
  }, []);

  return { pending, error, run, reset };
}
