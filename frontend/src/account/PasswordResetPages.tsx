/**
 * The two password reset pages: request a link, then spend it.
 *
 * @packageDocumentation
 */

import { readLinkToken, RESET_PASSWORD_PATH } from '@webbpulse/auth';
import { useAuthClient } from '@webbpulse/auth/react';
import { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ErrorNotice } from '../ui/Status';
import { AccountField, AccountForm, AccountScreen } from './AccountScreen';
import { FORGOT_PASSWORD_PATH, SIGN_IN_PATH, signInWithNotice } from './paths';
import { useSubmission } from './useSubmission';
import { LINK_INCOMPLETE } from './VerifyEmailPage';

/**
 * Shown when a request went through, whether or not the address has an
 * account.
 */
export const RESET_REQUESTED =
  'If that address has an account, a reset link is on its way.';

/** Shown when the two entered passwords differ. */
export const PASSWORDS_DIFFER = 'The two passwords do not match.';

/**
 * Requests a password reset link.
 *
 * @returns The page.
 */
export function ForgotPasswordPage() {
  const client = useAuthClient();
  const submission = useSubmission();
  const [email, setEmail] = useState('');
  const [notice, setNotice] = useState<string | null>(null);

  /** Requests a link for the entered address. */
  function onSubmit(): void {
    setNotice(null);
    submission.submit(async () => {
      const outcome = await client.requestPasswordReset({
        email: email.trim(),
      });
      if (!outcome.ok) {
        return outcome.message;
      }
      setNotice(outcome.detail ?? RESET_REQUESTED);
      return null;
    });
  }

  return (
    <AccountScreen title="Reset your password">
      <AccountForm
        label="Request a password reset link"
        action="Send a reset link"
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
      </AccountForm>
      {notice !== null && <p role="status">{notice}</p>}
      <p>
        <Link to={SIGN_IN_PATH}>Go to sign in</Link>
      </p>
    </AccountScreen>
  );
}

/**
 * Sets a new password with the token the reset email's link carries.
 *
 * @returns The page.
 */
export function ResetPasswordPage() {
  const client = useAuthClient();
  const navigate = useNavigate();
  const location = useLocation();
  const submission = useSubmission();
  const [password, setPassword] = useState('');
  const [repeated, setRepeated] = useState('');
  const token = readLinkToken({
    expectedPath: RESET_PASSWORD_PATH,
    url: `${location.pathname}${location.search}`,
  });

  if (token === null) {
    return (
      <AccountScreen title="Choose a new password">
        <ErrorNotice message={LINK_INCOMPLETE} />
        <p>
          <Link to={FORGOT_PASSWORD_PATH}>Request a new link</Link>
        </p>
      </AccountScreen>
    );
  }

  /**
   * Spends the link on the entered password.
   *
   * @param linkToken - The link's token.
   */
  function onSubmit(linkToken: string): void {
    submission.submit(async () => {
      if (password !== repeated) {
        return PASSWORDS_DIFFER;
      }
      const outcome = await client.confirmPasswordReset({
        token: linkToken,
        newPassword: password,
      });
      if (!outcome.ok) {
        return outcome.message;
      }
      await navigate(signInWithNotice('reset'), { replace: true });
      return null;
    });
  }

  return (
    <AccountScreen title="Choose a new password">
      <AccountForm
        label="Choose a new password"
        action="Change password"
        submission={submission}
        onSubmit={() => {
          onSubmit(token);
        }}
      >
        <AccountField
          label="New password"
          name="new-password"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
        />
        <AccountField
          label="Repeat the new password"
          name="repeat-password"
          type="password"
          autoComplete="new-password"
          value={repeated}
          onChange={setRepeated}
        />
      </AccountForm>
      <p>
        <Link to={FORGOT_PASSWORD_PATH}>Request a new link</Link>
      </p>
    </AccountScreen>
  );
}
