/**
 * The one view the console shows for a failed read.
 *
 * @packageDocumentation
 */

import { useEffect, useState } from 'react';
import { canRetry, retryWaitSeconds, type ApiFailure } from '../api/failure';
import { ErrorNotice } from './Status';

/** The longest delay a browser timer holds, in milliseconds. */
const MAX_TIMER_MS = 2_147_483_647;

/** Props for {@link RequestError}. */
export interface RequestErrorProps {
  /** Why the read failed. */
  readonly failure: ApiFailure;
  /** Runs the read again. */
  readonly onRetry: () => void;
}

/**
 * Shows why a read failed, with a retry when one could help. A wait the API
 * asked for holds the retry back until it has passed.
 *
 * @param props - The failure and the retry handler.
 * @returns An alert element.
 */
export function RequestError({ failure, onRetry }: RequestErrorProps) {
  const [waitedFor, setWaitedFor] = useState<ApiFailure | null>(null);
  const waitMs = Math.min(retryWaitSeconds(failure) * 1000, MAX_TIMER_MS);

  useEffect(() => {
    if (waitMs === 0) {
      return undefined;
    }
    const timer = setTimeout(() => {
      setWaitedFor(failure);
    }, waitMs);
    return () => {
      clearTimeout(timer);
    };
  }, [failure, waitMs]);

  const ready = canRetry(failure) && (waitMs === 0 || waitedFor === failure);
  return (
    <ErrorNotice
      message={failure.message}
      onRetry={ready ? onRetry : undefined}
    />
  );
}
