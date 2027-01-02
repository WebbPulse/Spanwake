import { AccountChangedError } from '@webbpulse/api-client';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { connectConsole } from '../connect';
import { ORG_STORAGE_KEY, PROFILE_PATH } from '../orgs/client';
import {
  FAKE_EMAIL,
  FAKE_PASSWORD,
  FakeApi,
  openConsole,
  ORG_A,
} from '../test/FakeApi';
import { ACCOUNT_UNKNOWN } from './session';

const { signal } = new AbortController();

/** The route that renews the session. */
const REFRESH = '/api/auth/refresh';

/**
 * Fills an account form in and submits it.
 *
 * @param action - The submit button's text.
 */
function submitCredentials(action: string): void {
  fireEvent.change(screen.getByLabelText('Email'), {
    target: { value: FAKE_EMAIL },
  });
  fireEvent.change(screen.getByLabelText('Password'), {
    target: { value: FAKE_PASSWORD },
  });
  fireEvent.click(screen.getByRole('button', { name: action }));
}

/**
 * Lists the console API requests a fake has answered.
 *
 * @param api - The fake.
 * @returns The URLs, in order.
 */
function consoleCalls(api: FakeApi): string[] {
  return api.calls.map(({ url }) => url).filter((url) => url.includes('/v1/'));
}

afterEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
});

describe('a session that moves to another account', () => {
  it('clears the account and loads afresh once, without signing out', async () => {
    const api = new FakeApi();
    openConsole('/', api);
    await screen.findByTestId('page-logs');
    await waitFor(() => {
      expect(window.localStorage.getItem(ORG_STORAGE_KEY)).toBe(ORG_A.org_id);
    });

    api.account = 'user-2';
    await expect(api.auth.refresh()).resolves.toBeNull();
    const renewals = api.callsTo(REFRESH).length;
    await expect(api.auth.refresh()).resolves.toBeNull();

    expect(api.reloads).toBe(1);
    expect(window.localStorage.getItem(ORG_STORAGE_KEY)).toBeNull();
    expect(api.callsTo('/api/auth/logout')).toEqual([]);
    expect(api.callsTo(REFRESH)).toHaveLength(renewals);
  });

  it('opens as the other account on the next page load', async () => {
    const api = new FakeApi();
    api.account = 'user-2';
    openConsole('/', api);
    expect(await screen.findByTestId('page-logs')).toBeInTheDocument();
    expect(api.auth.getAccountId()).toBe('user-2');
    expect(api.reloads).toBe(0);
  });

  it('sends none of the requests that were waiting on the renewal', async () => {
    const api = new FakeApi();
    await api.auth.initialize();
    const console = connectConsole({
      baseUrl: 'https://api.example.test',
      auth: api.auth,
      fetchImpl: api.fetch,
    });

    api.account = 'user-2';
    const renewal = api.auth.refresh();
    const outcomes = await Promise.allSettled([
      console.orgList.get(PROFILE_PATH),
      console.projects.listProjects(ORG_A.org_id, null, signal),
      console.projects.createProject(ORG_A.org_id, 'Web', signal),
      console.createOrg({ name: 'Acme', slug: 'acme' }, signal),
      console.queryClientFor(ORG_A.org_id).waitForQuery('q_1', signal),
      renewal,
    ]);

    expect(
      outcomes
        .slice(0, -1)
        .map(
          (outcome) =>
            outcome.status === 'rejected' &&
            outcome.reason instanceof AccountChangedError
        )
    ).toEqual([true, true, true, true, true]);
    expect(consoleCalls(api)).toEqual([]);
  });

  it('leaves an ordinary sign-out and an expired session alone', async () => {
    const api = new FakeApi();
    openConsole('/', api);
    await screen.findByTestId('page-logs');
    api.signedIn = false;
    await api.auth.refresh();
    expect(
      await screen.findByRole('heading', { name: 'Sign in' })
    ).toBeInTheDocument();
    expect(api.reloads).toBe(0);
  });
});

describe('a session that names no account', () => {
  it('lands on sign-in with the reason after a page load', async () => {
    const api = new FakeApi();
    api.account = null;
    openConsole('/', api);

    expect(await screen.findByText(ACCOUNT_UNKNOWN)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Sign in' })).toBeVisible();
    expect(window.location.pathname).toBe('/login');
    expect(api.callsTo(REFRESH)).toHaveLength(1);
    expect(consoleCalls(api)).toEqual([]);
    expect(api.reloads).toBe(0);
  });

  it('is refused on the sign-in page with the reason', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole('/login', api);
    await screen.findByRole('heading', { name: 'Sign in' });
    const renewals = api.callsTo(REFRESH).length;
    api.account = null;
    submitCredentials('Sign in');

    expect(await screen.findAllByText(ACCOUNT_UNKNOWN)).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
    expect(api.callsTo(REFRESH)).toHaveLength(renewals);
    expect(api.reloads).toBe(0);
  });

  it('is refused on the sign-up page with the reason', async () => {
    const api = new FakeApi({ signedIn: false });
    api.signUpSignsIn = true;
    openConsole('/register', api);
    await screen.findByRole('heading', { name: 'Create an account' });
    api.account = null;
    submitCredentials('Create account');

    expect(await screen.findByText(ACCOUNT_UNKNOWN)).toBeInTheDocument();
    expect(api.reloads).toBe(0);
  });
});

describe('a deliberate sign-in', () => {
  it.each([
    ['/login', 'Sign in'],
    ['/register', 'Create account'],
  ])('opens the console from %s', async (path, action) => {
    const api = new FakeApi({ signedIn: false });
    api.signUpSignsIn = true;
    openConsole(path, api);
    await screen.findByRole('button', { name: action });
    submitCredentials(action);
    expect(await screen.findByTestId('page-logs')).toBeInTheDocument();
    expect(api.reloads).toBe(0);
  });
});
