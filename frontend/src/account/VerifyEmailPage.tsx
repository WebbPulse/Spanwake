/**
 * The page a verification email links to.
 *
 * @packageDocumentation
 */

import { useAuthClient, useEmailVerificationLink } from '@webbpulse/auth/react';
import { useState } from 'react';
import { Link, Navigate } from 'react-router-dom';
import { ErrorNotice, Loading } from '../ui/Status';
import { AccountScreen } from './AccountScreen';
import { SIGN_IN_PATH, signInWithNotice } from './paths';
import { ResendVerificationForm } from './ResendVerificationForm';
import { useMailedLink } from './useMailedLink';
import { UNREACHABLE } from './useSubmission';

/** Shown for a link that arrived without its token. */
export const LINK_INCOMPLETE =
  'This link is incomplete. Open the link from your email again.';

/**
 * Holds the link while the page is open, so an attempt that never got an
 * answer can be made again although the URL no longer carries the token.
 *
 * @returns The page.
 */
export function VerifyEmailPage() {
  const link = useMailedLink();
  const [attempt, setAttempt] = useState(0);

  return (
    <VerifyEmailAttempt
      key={attempt}
      link={link}
      onRetry={() => {
        setAttempt((current) => current + 1);
      }}
    />
  );
}

/** Props for {@link VerifyEmailAttempt}. */
interface VerifyEmailAttemptProps {
  /** The path and query string the page was opened with, token included. */
  readonly link: string;
  /** Starts over with the same link. */
  readonly onRetry: () => void;
}

/**
 * Spends the link's token once, then sends the user to sign in, offers a new
 * link when this one was refused, or offers another try when the API could
 * not be reached.
 *
 * @param props - The link and the retry handler.
 * @returns The attempt.
 */
function VerifyEmailAttempt({ link, onRetry }: VerifyEmailAttemptProps) {
  const client = useAuthClient();
  const state = useEmailVerificationLink({
    client,
    url: link,
  });

  if (state.kind === 'confirmed') {
    return <Navigate to={signInWithNotice('verified')} replace />;
  }
  if (state.kind === 'confirming') {
    return (
      <AccountScreen title="Verify your email">
        <Loading label="Verifying your email address" />
      </AccountScreen>
    );
  }
  const problem =
    state.kind === 'refused'
      ? state.message
      : state.kind === 'missing-token'
        ? LINK_INCOMPLETE
        : UNREACHABLE;
  return (
    <AccountScreen title="Verify your email">
      <ErrorNotice
        message={problem}
        onRetry={state.kind === 'failed' ? onRetry : undefined}
      />
      <ResendVerificationForm />
      <p>
        <Link to={SIGN_IN_PATH}>Go to sign in</Link>
      </p>
    </AccountScreen>
  );
}
