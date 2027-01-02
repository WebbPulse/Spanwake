/**
 * The sign-in page.
 *
 * @packageDocumentation
 */

import { ApiError } from '@webbpulse/api-client';
import { useAuth } from '@webbpulse/auth/react';
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ErrorNotice } from '../ui/Status';
import { AccountField, AccountForm, AccountScreen } from './AccountScreen';
import { FORGOT_PASSWORD_PATH, readSignInNotice, SIGN_UP_PATH } from './paths';
import { ResendVerificationForm } from './ResendVerificationForm';
import { ACCOUNT_UNKNOWN, isAccountUnknown } from './session';
import { needsVerification, useSubmission } from './useSubmission';

/** Shown for refused credentials, never saying which one was wrong. */
export const CREDENTIALS_REFUSED =
  'Sign-in failed. Check your email and password and try again.';

/** Shown when the account needs a second factor the console cannot collect. */
export const SECOND_FACTOR_UNSUPPORTED =
  'This account needs a second sign-in step, which the console does not support yet.';

/** Shown when the account's address is not verified yet. */
export const VERIFY_FIRST =
  'Verify your email address before signing in. Request a new link if you need one.';

/**
 * Signs a user in. The guest guard around the page moves a signed-in user on
 * to where they were headed.
 *
 * @returns The page.
 */
export function SignInPage() {
  const { login, error: sessionError } = useAuth();
  const [searchParams] = useSearchParams();
  const submission = useSubmission();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [unverified, setUnverified] = useState(false);
  const notice = readSignInNotice(searchParams);
  const refusedOnLoad =
    submission.problem === null && isAccountUnknown(sessionError);

  /** Signs in with the entered credentials. */
  function onSubmit(): void {
    setUnverified(false);
    submission.submit(async () => {
      try {
        const outcome = await login({ email: email.trim(), password });
        return outcome.mfaRequired ? SECOND_FACTOR_UNSUPPORTED : null;
      } catch (error) {
        if (needsVerification(error)) {
          setUnverified(true);
          return VERIFY_FIRST;
        }
        if (error instanceof ApiError && error.status === 401) {
          return CREDENTIALS_REFUSED;
        }
        throw error;
      }
    });
  }

  return (
    <AccountScreen title="Sign in">
      {refusedOnLoad && <ErrorNotice message={ACCOUNT_UNKNOWN} />}
      {notice !== null && <p role="status">{notice}</p>}
      <AccountForm
        label="Sign in"
        action="Sign in"
        submission={submission}
        onSubmit={onSubmit}
      >
        <AccountField
          label="Email"
          name="email"
          type="email"
          autoComplete="username"
          value={email}
          onChange={setEmail}
        />
        <AccountField
          label="Password"
          name="password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={setPassword}
        />
      </AccountForm>
      {unverified && <ResendVerificationForm initialEmail={email.trim()} />}
      <p>
        <Link to={FORGOT_PASSWORD_PATH}>Forgot your password?</Link>
      </p>
      <p>
        No account yet? <Link to={SIGN_UP_PATH}>Create an account</Link>
      </p>
    </AccountScreen>
  );
}
