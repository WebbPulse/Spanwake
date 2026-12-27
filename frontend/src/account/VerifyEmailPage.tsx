/**
 * The page a verification email links to.
 *
 * @packageDocumentation
 */

import { useAuthClient, useEmailVerificationLink } from '@webbpulse/auth/react';
import { Link, Navigate, useLocation } from 'react-router-dom';
import { ErrorNotice, Loading } from '../ui/Status';
import { AccountScreen } from './AccountScreen';
import { SIGN_IN_PATH, signInWithNotice } from './paths';
import { ResendVerificationForm } from './ResendVerificationForm';
import { UNREACHABLE } from './useSubmission';

/** Shown for a link that arrived without its token. */
export const LINK_INCOMPLETE =
  'This link is incomplete. Open the link from your email again.';

/**
 * Spends the link's token once, then sends the user to sign in, or offers a
 * new link when this one was refused.
 *
 * @returns The page.
 */
export function VerifyEmailPage() {
  const client = useAuthClient();
  const location = useLocation();
  const state = useEmailVerificationLink({
    client,
    url: `${location.pathname}${location.search}`,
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
      <ErrorNotice message={problem} />
      <ResendVerificationForm />
      <p>
        <Link to={SIGN_IN_PATH}>Go to sign in</Link>
      </p>
    </AccountScreen>
  );
}
