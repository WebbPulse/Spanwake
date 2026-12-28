/**
 * Runs an account form's request and reports why it was refused.
 *
 * @packageDocumentation
 */

import { ApiError, getWebbPulseError } from '@webbpulse/api-client';
import { useCallback, useState } from 'react';

/** Shown when a request never got an answer from the identity routes. */
export const UNREACHABLE =
  'Spanwake could not be reached. Check your connection and try again.';

/**
 * The codes the identity routes send until an address is verified: sign-up
 * answers the first, and sign-in with the right password the second.
 */
const UNVERIFIED_CODES: ReadonlySet<string> = new Set([
  'EMAIL_VERIFICATION_REQUIRED',
  'EMAIL_NOT_VERIFIED',
]);

/**
 * Tells an unverified address from any other refusal.
 *
 * @param error - What the request rejected with.
 * @returns Whether the account's address must be verified first.
 */
export function needsVerification(error: unknown): boolean {
  if (!(error instanceof ApiError)) {
    return false;
  }
  const { errorCode } = getWebbPulseError(error);
  return errorCode !== undefined && UNVERIFIED_CODES.has(errorCode);
}

/**
 * Describes why an account request failed.
 *
 * @param error - What the request rejected with.
 * @returns The server's message, or that it could not be reached.
 */
export function describeAccountError(error: unknown): string {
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
