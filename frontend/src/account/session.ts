/**
 * The console's session: the auth client every request takes its token from,
 * and what the page does when the browser's session moves to another account.
 *
 * @packageDocumentation
 */

import { clearSharedReads } from '@webbpulse/api-client';
import { clearPolledQueryCache } from '@webbpulse/api-client/react';
import {
  AuthSessionEndedError,
  createAuthClient,
  type AuthClient,
  type AuthClientOptions,
} from '@webbpulse/auth';
import { ORG_STORAGE_KEY } from '../orgs/client';

/** Shown when the API signed someone in without saying which account it is. */
export const ACCOUNT_UNKNOWN =
  'Sign-in could not be completed because the account could not be confirmed. Try signing in again.';

/** What the console's session is built from. */
export interface ConsoleAuthOptions extends Omit<
  AuthClientOptions,
  'onSessionEnded'
> {
  /** Loads the console afresh; injectable for tests. */
  readonly reload?: () => void;
}

/**
 * Tells a sign-in refused for naming no account from any other failure.
 *
 * @param error - What a session call rejected with or recorded.
 * @returns Whether the account was unknown.
 */
export function isAccountUnknown(error: unknown): boolean {
  return (
    error instanceof AuthSessionEndedError && error.reason === 'account-unknown'
  );
}

/**
 * Loads the console's first page from the server, so nothing the page held, its
 * address included, carries over.
 */
function loadAfresh(): void {
  window.location.replace('/');
}

/** Forgets what the page and the browser remember for the last account. */
function clearAccountData(): void {
  clearSharedReads();
  clearPolledQueryCache();
  try {
    window.localStorage.removeItem(ORG_STORAGE_KEY);
  } catch {
    return;
  }
}

/**
 * Builds the console's session. When the browser's session moves to another
 * account, the page forgets the earlier account's data and loads afresh, once.
 * The server's sign-out is not called, as the session is the other account's.
 *
 * @param options - The auth client's options and how to load the page afresh.
 * @returns The auth client.
 */
export function createConsoleAuth({
  reload = loadAfresh,
  ...options
}: ConsoleAuthOptions): AuthClient {
  let reloading = false;
  return createAuthClient({
    ...options,
    onSessionEnded: (error) => {
      if (error.reason !== 'account-changed' || reloading) {
        return;
      }
      reloading = true;
      clearAccountData();
      reload();
    },
  });
}
