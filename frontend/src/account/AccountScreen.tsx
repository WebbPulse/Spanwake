/**
 * The frame, fields and buttons the account screens share.
 *
 * @packageDocumentation
 */

import { useAuthClient } from '@webbpulse/auth/react';
import type { ReactNode, SyntheticEvent } from 'react';
import { ConsoleFooter } from '../shell/ConsoleFooter';
import { Logo } from '../ui/Logo';
import { ErrorNotice } from '../ui/Status';
import type { Submission } from './useSubmission';

/** Props for {@link AccountShell}. */
export interface AccountShellProps {
  /** Shown at the end of the top bar, such as a sign-out button. */
  readonly actions?: ReactNode;
  /** The page's content. */
  readonly children: ReactNode;
}

/**
 * The console's frame without its navigation, for anything shown before an
 * org is open.
 *
 * @param props - The top bar actions and the content.
 * @returns The page's root element.
 */
export function AccountShell({ actions, children }: AccountShellProps) {
  return (
    <div className="sw-console" data-testid="page-console">
      <header className="sw-topbar">
        <Logo />
        {actions !== undefined && (
          <div className="sw-topbar__end">{actions}</div>
        )}
      </header>
      <main className="sw-main">{children}</main>
      <ConsoleFooter />
    </div>
  );
}

/** Props for {@link AccountScreen}. */
export interface AccountScreenProps extends AccountShellProps {
  /** The screen's heading. */
  readonly title: string;
}

/**
 * Shows one account screen as a titled card inside the console's frame.
 *
 * @param props - The heading, top bar actions and content.
 * @returns The page.
 */
export function AccountScreen({
  title,
  actions,
  children,
}: AccountScreenProps) {
  return (
    <AccountShell actions={actions}>
      <section className="sw-account" aria-labelledby="sw-account-title">
        <h2 id="sw-account-title">{title}</h2>
        {children}
      </section>
    </AccountShell>
  );
}

/** Props for {@link AccountField}. */
export interface AccountFieldProps {
  /** The field's visible label. */
  readonly label: string;
  /** The input's name. */
  readonly name: string;
  /** The input's type. */
  readonly type: 'email' | 'password' | 'text';
  /** What a browser or password manager may fill in. */
  readonly autoComplete: string;
  /** The current value. */
  readonly value: string;
  /** Takes each new value. */
  readonly onChange: (value: string) => void;
}

/**
 * A required, labelled input.
 *
 * @param props - The label, input attributes and value.
 * @returns The field.
 */
export function AccountField({
  label,
  name,
  type,
  autoComplete,
  value,
  onChange,
}: AccountFieldProps) {
  return (
    <label className="sw-account__field">
      {label}
      <input
        name={name}
        type={type}
        autoComplete={autoComplete}
        required
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
    </label>
  );
}

/** Props for {@link AccountForm}. */
export interface AccountFormProps {
  /** The form's accessible name. */
  readonly label: string;
  /** The submit button's text. */
  readonly action: string;
  /** The request's state. */
  readonly submission: Pick<Submission, 'pending' | 'problem'>;
  /** Whether submitting is held back for another reason. */
  readonly disabled?: boolean;
  /** Called on submit, with the browser's own submission prevented. */
  readonly onSubmit: () => void;
  /** The fields. */
  readonly children: ReactNode;
}

/**
 * A form with its fields, the reason it was refused and a submit button.
 *
 * @param props - The labels, request state, handler and fields.
 * @returns The form.
 */
export function AccountForm({
  label,
  action,
  submission,
  disabled = false,
  onSubmit,
  children,
}: AccountFormProps) {
  return (
    <form
      className="sw-account__form"
      aria-label={label}
      onSubmit={(event: SyntheticEvent) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      {children}
      {submission.problem !== null && (
        <ErrorNotice message={submission.problem} />
      )}
      <button
        type="submit"
        className="sw-button"
        aria-busy={submission.pending}
        disabled={submission.pending || disabled}
      >
        {action}
      </button>
    </form>
  );
}

/**
 * Ends the session. The signed-in guard then sends the visitor to sign in.
 *
 * @returns The button.
 */
export function SignOutButton() {
  const client = useAuthClient();
  return (
    <button
      type="button"
      className="sw-button sw-button--plain sw-button--small"
      onClick={() => {
        void client.logout();
      }}
    >
      Sign out
    </button>
  );
}
