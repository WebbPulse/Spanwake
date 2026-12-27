/**
 * The sign-up page.
 *
 * @packageDocumentation
 */

import { useAuthClient } from '@webbpulse/auth/react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { AccountField, AccountForm, AccountScreen } from './AccountScreen';
import { SIGN_IN_PATH } from './paths';
import { ResendVerificationForm } from './ResendVerificationForm';
import { needsVerification, useSubmission } from './useSubmission';

/**
 * Shown after any accepted sign-up, so it never says whether the address
 * already had an account.
 */
export const CHECK_YOUR_EMAIL =
  'Open the link we sent to verify your address, then sign in.';

/**
 * Creates an account, then asks the user to verify their address. When the
 * API signs the new account in straight away, the guest guard moves on.
 *
 * @returns The page.
 */
export function SignUpPage() {
  const client = useAuthClient();
  const submission = useSubmission();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [awaitingVerification, setAwaitingVerification] = useState(false);

  /** Registers the entered email and password. */
  function onSubmit(): void {
    submission.submit(async () => {
      try {
        const outcome = await client.signUp({ email: email.trim(), password });
        setAwaitingVerification(!outcome.signedIn);
      } catch (error) {
        if (!needsVerification(error)) {
          throw error;
        }
        setAwaitingVerification(true);
      }
      return null;
    });
  }

  if (awaitingVerification) {
    return (
      <AccountScreen title="Check your email">
        <p role="status">{CHECK_YOUR_EMAIL}</p>
        <ResendVerificationForm initialEmail={email.trim()} />
        <p>
          <Link to={SIGN_IN_PATH}>Go to sign in</Link>
        </p>
      </AccountScreen>
    );
  }

  return (
    <AccountScreen title="Create an account">
      <AccountForm
        label="Create an account"
        action="Create account"
        submission={submission}
        onSubmit={onSubmit}
      >
        <AccountField
          label="Email"
          name="email"
          type="email"
          autoComplete="email"
          value={email}
          onChange={setEmail}
        />
        <AccountField
          label="Password"
          name="password"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
        />
      </AccountForm>
      <p>
        Already have an account? <Link to={SIGN_IN_PATH}>Sign in</Link>
      </p>
    </AccountScreen>
  );
}
