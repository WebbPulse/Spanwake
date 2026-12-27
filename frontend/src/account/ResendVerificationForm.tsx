/**
 * The form that requests a new verification link.
 *
 * @packageDocumentation
 */

import {
  useAuthClient,
  useEmailVerificationResend,
} from '@webbpulse/auth/react';
import { useState } from 'react';
import { AccountField, AccountForm } from './AccountScreen';
import { useSubmission } from './useSubmission';

/**
 * Shown when a request went through, whether or not the address has an
 * account.
 */
export const LINK_REQUESTED =
  'If that address has an account to verify, a new link is on its way.';

/** Props for {@link ResendVerificationForm}. */
export interface ResendVerificationFormProps {
  /** The address to fill in, such as the one just registered. */
  readonly initialEmail?: string;
}

/**
 * Requests a new verification link, holding back repeats while the shared
 * resend cooldown runs.
 *
 * @param props - The address to start from.
 * @returns The form.
 */
export function ResendVerificationForm({
  initialEmail = '',
}: ResendVerificationFormProps) {
  const client = useAuthClient();
  const { send, remaining } = useEmailVerificationResend({ client });
  const submission = useSubmission();
  const [email, setEmail] = useState(initialEmail);
  const [notice, setNotice] = useState<string | null>(null);

  /** Requests a link for the entered address. */
  function onSubmit(): void {
    setNotice(null);
    submission.submit(async () => {
      const outcome = await send(email.trim());
      if (outcome === null) {
        return null;
      }
      if (!outcome.ok) {
        return outcome.message;
      }
      setNotice(outcome.detail ?? LINK_REQUESTED);
      return null;
    });
  }

  return (
    <>
      <AccountForm
        label="Request a new verification link"
        action="Send a new link"
        submission={submission}
        disabled={remaining > 0}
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
      </AccountForm>
      {notice !== null && <p role="status">{notice}</p>}
      {remaining > 0 && (
        <p className="sw-muted">
          You can request another link in {remaining} seconds.
        </p>
      )}
    </>
  );
}
