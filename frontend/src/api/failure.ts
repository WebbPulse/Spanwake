/**
 * Sorts everything an API call can throw into one typed union, with the
 * sentence and the retry advice each view shows for it.
 *
 * @packageDocumentation
 */

import { AccountChangedError } from '@webbpulse/api-client';
import {
  ApiError,
  NetworkError,
  NotSignedInError,
  QueryFailedError,
} from './client';
import { DecodeError } from './decode';

/** What every failure carries. */
interface FailureBase {
  /** A sentence that is safe to show. */
  readonly message: string;
}

/** Why an API call failed, narrowed by `kind`. */
export type ApiFailure =
  | (FailureBase & {
      readonly kind: 'unauthorized';
      /** Whether a session was refused, rather than never started. */
      readonly expired: boolean;
    })
  | (FailureBase & { readonly kind: 'forbidden' })
  | (FailureBase & { readonly kind: 'not_found' })
  | (FailureBase & { readonly kind: 'rejected' })
  | (FailureBase & {
      readonly kind: 'rate_limited';
      /** The seconds the API asked for, or null when it named none. */
      readonly retryAfterSeconds: number | null;
    })
  | (FailureBase & {
      readonly kind: 'query_failed';
      /** Whether the query ran out of time. */
      readonly timedOut: boolean;
    })
  | (FailureBase & {
      readonly kind: 'unavailable';
      /** The seconds the API asked for, or null when it named none. */
      readonly retryAfterSeconds: number | null;
    })
  | (FailureBase & { readonly kind: 'network' })
  | (FailureBase & { readonly kind: 'invalid_response' })
  | (FailureBase & { readonly kind: 'unexpected' });

/**
 * Words a wait for a person.
 *
 * @param seconds - The wait, in seconds.
 * @returns The wait in seconds, minutes or hours, rounded up.
 */
function describeWait(seconds: number): string {
  const [amount, unit] =
    seconds < 60
      ? [seconds, 'second']
      : seconds < 3600
        ? [Math.ceil(seconds / 60), 'minute']
        : [Math.ceil(seconds / 3600), 'hour'];
  return `${String(amount)} ${unit}${amount === 1 ? '' : 's'}`;
}

/**
 * Sorts a refused or failed response by its status.
 *
 * @param error - The API's answer.
 * @returns The failure.
 */
function classifyStatus(error: ApiError): ApiFailure {
  const { status, detail, retryAfterSeconds } = error;
  if (status === 401) {
    return {
      kind: 'unauthorized',
      expired: true,
      message: 'Your session has expired. Sign in again to continue.',
    };
  }
  if (status === 403) {
    return {
      kind: 'forbidden',
      message: detail ?? 'You do not have access to this.',
    };
  }
  if (status === 404) {
    return {
      kind: 'not_found',
      message:
        detail ?? 'This does not exist, or you do not have access to it.',
    };
  }
  if (status === 429) {
    return {
      kind: 'rate_limited',
      retryAfterSeconds,
      message:
        retryAfterSeconds === null || retryAfterSeconds === 0
          ? 'Too many requests. Wait a moment, then try again.'
          : `Too many requests. Wait ${describeWait(retryAfterSeconds)}, then try again.`,
    };
  }
  if (status >= 500) {
    return {
      kind: 'unavailable',
      retryAfterSeconds,
      message: 'Spanwake could not complete this request. Try again shortly.',
    };
  }
  return {
    kind: 'rejected',
    message: detail ?? 'Spanwake did not accept this request.',
  };
}

/**
 * Sorts anything an API call threw. Text the API did not write for a person,
 * such as a runtime error or a proxy's page, never reaches the message.
 *
 * @param error - What was thrown.
 * @returns The failure to show.
 */
export function classifyFailure(error: unknown): ApiFailure {
  if (error instanceof ApiError) {
    return classifyStatus(error);
  }
  if (error instanceof NotSignedInError) {
    return {
      kind: 'unauthorized',
      expired: false,
      message: 'You are not signed in.',
    };
  }
  if (error instanceof AccountChangedError) {
    return {
      kind: 'unauthorized',
      expired: true,
      message: 'The signed-in account changed. Reload the page to continue.',
    };
  }
  if (error instanceof QueryFailedError) {
    return {
      kind: 'query_failed',
      timedOut: error.timedOut,
      message: error.message,
    };
  }
  if (error instanceof NetworkError) {
    return {
      kind: 'network',
      message:
        'Spanwake could not be reached. Check your connection and try again.',
    };
  }
  if (error instanceof DecodeError) {
    return {
      kind: 'invalid_response',
      message:
        'Spanwake sent a response this page cannot read. Reload the page to get the latest version.',
    };
  }
  return { kind: 'unexpected', message: 'Something went wrong. Try again.' };
}

/**
 * Tells whether sending the same request again could succeed.
 *
 * @param failure - The failure.
 * @returns True when a retry is worth offering.
 */
export function canRetry(failure: ApiFailure): boolean {
  switch (failure.kind) {
    case 'rate_limited':
    case 'query_failed':
    case 'unavailable':
    case 'network':
    case 'unexpected':
      return true;
    case 'unauthorized':
    case 'forbidden':
    case 'not_found':
    case 'rejected':
    case 'invalid_response':
      return false;
  }
}

/**
 * Reads how long the API asked callers to wait before retrying.
 *
 * @param failure - The failure.
 * @returns The wait in seconds, zero when none was asked for.
 */
export function retryWaitSeconds(failure: ApiFailure): number {
  return failure.kind === 'rate_limited' || failure.kind === 'unavailable'
    ? (failure.retryAfterSeconds ?? 0)
    : 0;
}
