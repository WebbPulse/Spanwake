/**
 * Runs an account form's request and reports why it was refused.
 *
 * @packageDocumentation
 */

import { ApiError, getWebbPulseError } from '@webbpulse/api-client';
import { useCallback, useState } from 'react';
import { ACCOUNT_UNKNOWN, isAccountUnknown } from './session';

/** Shown when a request never got an answer from the identity routes. */
export const UNREACHABLE =
  'Spanwake could not be reached. Check your connection and try again.';

/** The code the identity routes send until an address is verified. */
const VERIFICATION_REQUIRED_CODE = 'EMAIL_VERIFICATION_REQUIRED';

/**
 * Tells an unverified address from any other refusal.
 *
 * @param error - What the request rejected with.
 * @returns Whether the account's address must be verified first.
 */
export function needsVerification(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    getWebbPulseError(error).errorCode === VERIFICATION_REQUIRED_CODE
  );
}

/**
 * Describes why an account request failed.
 *
 * @param error - What the request rejected with.
 * @returns The server's message, that the sign-in named no account, or that the
 *   server could not be reached.
 */
export function describeAccountError(error: unknown): string {
  if (isAccountUnknown(error)) {
    return ACCOUNT_UNKNOWN;
  }
  return error instanceof ApiError
    ? getWebbPulseError(error).message
    : UNREACHABLE;
}

/** The state of an account form's request. */
export interface Submission {
  /** True while the request is in flight. */
  readonly pending: boolean;
  /** Why the last request was refused, or null. */
  readonly problem: string | null;
  /**
   * Starts a request. It resolves to a sentence when it was refused in a way
   * the form words itself, and to null when it went through.
   */
  readonly submit: (work: () => Promise<string | null>) => void;
}

/**
 * Tracks an account form's request.
 *
 * @returns The request's state and its runner.
 */
export function useSubmission(): Submission {
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const submit = useCallback((work: () => Promise<string | null>) => {
    setPending(true);
    setProblem(null);
    work()
      .catch(describeAccountError)
      .then((refusal) => {
        setPending(false);
        setProblem(refusal);
      })
      .catch(() => undefined);
  }, []);

  return { pending, problem, submit };
}
