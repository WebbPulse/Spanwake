import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import {
  PASSWORDS_DIFFER,
  RESET_REQUESTED,
} from './account/PasswordResetPages';
import { CREDENTIALS_REFUSED, VERIFY_FIRST } from './account/SignInPage';
import { CHECK_YOUR_EMAIL } from './account/SignUpPage';
import { SLUG_RULES } from './orgs/CreateOrgPage';
import {
  FAKE_EMAIL,
  FAKE_LINK_TOKEN,
  FAKE_PASSWORD,
  FakeApi,
  INVALID_LINK,
  openConsole,
  ORG_A,
  ORG_B,
  OTHER_ORG_ID,
} from './test/FakeApi';

/**
 * Types into a labelled field.
 *
 * @param label - The field's label.
 * @param value - The value to enter.
 */
function fill(label: string, value: string): void {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

/**
 * Clicks a button by its name.
 *
 * @param name - The button's text.
 */
function press(name: string): void {
  fireEvent.click(screen.getByRole('button', { name }));
}

/**
 * Enters credentials on the sign-in page and submits them.
 *
 * @param password - The password.
 */
async function signIn(password: string): Promise<void> {
  await screen.findByRole('heading', { name: 'Sign in' });
  fill('Email', FAKE_EMAIL);
  fill('Password', password);
  press('Sign in');
}

/**
 * Picks an org in the top bar's switcher.
 *
 * @param orgId - The org to pick.
 */
async function pickOrg(orgId: string): Promise<void> {
  fireEvent.change(await screen.findByRole('combobox', { name: 'Org' }), {
    target: { value: orgId },
  });
}

/**
 * Builds an org's project list path.
 *
 * @param orgId - The org.
 * @returns The path.
 */
function projectsOf(orgId: string): string {
  return `/v1/orgs/${orgId}/projects`;
}

/**
 * Builds the path that starts an org's log search.
 *
 * @param orgId - The org.
 * @returns The path.
 */
function logSearchOf(orgId: string): string {
  return `/v1/orgs/${orgId}/query/logs`;
}

/**
 * Builds the path that starts an org's trace search.
 *
 * @param orgId - The org.
 * @returns The path.
 */
function traceSearchOf(orgId: string): string {
  return `/v1/orgs/${orgId}/query/trace-search`;
}

/**
 * Builds an org's catalog path.
 *
 * @param orgId - The org.
 * @returns The path.
 */
function catalogOf(orgId: string): string {
  return `/v1/orgs/${orgId}/catalog`;
}

/**
 * Reads the address bar.
 *
 * @returns The path and query string.
 */
function currentUrl(): string {
  return `${window.location.pathname}${window.location.search}`;
}

afterEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
});

describe('guarded routes', () => {
  it('sends a visitor to sign in without calling the console API', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole('/', api);

    expect(
      await screen.findByRole('heading', { name: 'Sign in' })
    ).toBeInTheDocument();
    expect(screen.getByTestId('page-console')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/login');
    expect(api.calls.filter((call) => call.url.includes('/v1/'))).toEqual([]);
  });

  it.each([
    ['/login', 'Sign in'],
    ['/register', 'Create an account'],
  ])('shows a visitor the contact address on %s', async (path, heading) => {
    openConsole(path, new FakeApi({ signedIn: false }));
    await screen.findByRole('heading', { name: heading });

    const footer = within(screen.getByRole('contentinfo'));
    expect(
      footer.getByRole('link', { name: 'support@spanwake.dev' })
    ).toHaveAttribute('href', 'mailto:support@spanwake.dev');
  });

  it('returns to the page the visitor asked for after signing in', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole('/o/globex?view=projects', api);
    await signIn(FAKE_PASSWORD);

    expect(await screen.findByTestId('page-projects')).toBeInTheDocument();
    expect(currentUrl()).toBe('/o/globex?view=projects');
    expect(api.callsTo(projectsOf(ORG_A.org_id))).toEqual([]);
  });

  it('moves a signed-in user off the sign-in page', async () => {
    openConsole('/login', new FakeApi());
    expect(await screen.findByTestId('page-logs')).toBeInTheDocument();
  });

  it('returns to sign in after signing out', async () => {
    openConsole('/', new FakeApi());
    await screen.findByTestId('page-logs');
    press('Sign out');
    expect(
      await screen.findByRole('heading', { name: 'Sign in' })
    ).toBeInTheDocument();
  });
});

describe('access token', () => {
  it('reaches the query and projects clients', async () => {
    const api = new FakeApi();
    openConsole('/', api);
    await waitFor(() => {
      expect(api.callsTo(logSearchOf(ORG_A.org_id))).not.toEqual([]);
    });
    fireEvent.click(screen.getByRole('link', { name: 'Projects' }));
    await waitFor(() => {
      expect(api.callsTo(projectsOf(ORG_A.org_id))).not.toEqual([]);
    });

    const token = await api.auth.waitForToken();
    expect(token).not.toBeNull();
    const sent = api.calls.filter((call) => call.url.includes('/v1/'));
    expect(new Set(sent.map((call) => call.authorization))).toEqual(
      new Set([`Bearer ${String(token)}`])
    );
  });
});

describe('orgs', () => {
  it('re-scopes projects and the URL when the org is switched', async () => {
    const api = new FakeApi();
    openConsole('/o/acme?view=projects&project=prj_1', api);
    await screen.findByTestId('page-projects');
    await pickOrg(ORG_B.org_id);

    await waitFor(() => {
      expect(api.callsTo(projectsOf(ORG_B.org_id))).not.toEqual([]);
    });
    expect(currentUrl()).toBe('/o/globex?view=projects');
  });

  it('goes back to the org it was switched from', async () => {
    const api = new FakeApi();
    openConsole('/o/acme?view=projects', api);
    await screen.findByTestId('page-projects');
    await pickOrg(ORG_B.org_id);
    await waitFor(() => {
      expect(currentUrl()).toBe('/o/globex?view=projects');
    });
    window.history.back();
    await waitFor(() => {
      expect(api.callsTo(projectsOf(ORG_A.org_id))).toHaveLength(2);
    });
    expect(currentUrl()).toBe('/o/acme?view=projects');
    expect(screen.getByRole('combobox', { name: 'Org' })).toHaveValue(
      ORG_A.org_id
    );
  });

  it('leaves a trace for the trace list when the org is switched', async () => {
    const api = new FakeApi();
    openConsole(`/o/acme?view=trace&trace=${'ab'.repeat(16)}`, api);
    await screen.findByTestId('page-trace');
    await pickOrg(ORG_B.org_id);
    expect(await screen.findByTestId('page-traces')).toBeInTheDocument();
    expect(currentUrl()).toBe('/o/globex?view=traces');
  });

  it('names the current org in a URL that names none', async () => {
    openConsole('/?view=traces&errors=1', new FakeApi());
    await screen.findByTestId('page-traces');
    await waitFor(() => {
      expect(currentUrl()).toBe('/o/acme?view=traces&errors=1');
    });
    expect(screen.getByRole('link', { name: 'Logs' })).toHaveAttribute(
      'href',
      '/o/acme'
    );
  });

  it('moves a link that names the org by its id to the slug', async () => {
    const api = new FakeApi();
    openConsole(`/?view=projects&org=${ORG_B.org_id}&project=prj_1`, api);
    await screen.findByTestId('page-projects');
    await waitFor(() => {
      expect(currentUrl()).toBe('/o/globex?view=projects&project=prj_1');
    });
    expect(api.callsTo(projectsOf(ORG_A.org_id))).toEqual([]);
  });

  it('runs the log search again when the org is switched', async () => {
    const api = new FakeApi();
    openConsole('/', api);
    await waitFor(() => {
      expect(api.callsTo(logSearchOf(ORG_A.org_id))).toHaveLength(1);
    });
    await pickOrg(ORG_B.org_id);
    await waitFor(() => {
      expect(api.callsTo(logSearchOf(ORG_B.org_id))).toHaveLength(1);
    });
    expect(api.callsTo(logSearchOf(ORG_A.org_id))).toHaveLength(1);
  });

  it('runs the trace search in the org switched to, keeping its filters', async () => {
    const api = new FakeApi();
    openConsole('/o/acme?view=traces&errors=1', api);
    await waitFor(() => {
      expect(api.callsTo(traceSearchOf(ORG_A.org_id))).toHaveLength(1);
    });
    expect(api.callsTo(traceSearchOf(ORG_B.org_id))).toEqual([]);
    await pickOrg(ORG_B.org_id);
    await waitFor(() => {
      expect(api.callsTo(traceSearchOf(ORG_B.org_id))).toHaveLength(1);
    });
    expect(api.callsTo(traceSearchOf(ORG_A.org_id))).toHaveLength(1);
    expect(currentUrl()).toBe('/o/globex?view=traces&errors=1');
  });

  it('reads the pickers’ values from the org switched to', async () => {
    const api = new FakeApi();
    openConsole('/', api);
    await waitFor(() => {
      expect(api.callsTo(catalogOf(ORG_A.org_id))).toHaveLength(2);
    });
    expect(api.callsTo(catalogOf(ORG_B.org_id))).toEqual([]);
    await pickOrg(ORG_B.org_id);
    await waitFor(() => {
      expect(api.callsTo(catalogOf(ORG_B.org_id))).toHaveLength(2);
    });
    expect(api.callsTo(catalogOf(ORG_A.org_id))).toHaveLength(2);
  });

  it.each([
    '/o/initech',
    '/o/initech?view=traces',
    `/o/initech?view=trace&trace=${'ab'.repeat(16)}`,
    '/o/initech?view=projects&project=prj_1',
    `/?view=projects&org=${OTHER_ORG_ID}`,
  ])('asks nothing for %s, an org the user is not in', async (url) => {
    const api = new FakeApi();
    openConsole(url, api);
    expect(await screen.findByTestId('page-org-not-found')).toBeInTheDocument();
    expect(currentUrl()).toBe(url);
    expect(api.calls.filter((call) => call.url.includes('/v1/orgs'))).toEqual(
      []
    );
    fireEvent.click(screen.getByRole('link', { name: 'Logs' }));
    expect(await screen.findByTestId('page-logs')).toBeInTheDocument();
    expect(currentUrl()).toBe('/o/acme');
  });

  it('has a user with no org create one, then opens it', async () => {
    const api = new FakeApi({ orgs: [] });
    openConsole('/', api);
    await screen.findByRole('heading', { name: 'Create your first org' });
    fill('Name', 'Café Ops');
    expect(screen.getByLabelText('Short name')).toHaveValue('cafe-ops');
    press('Create org');

    expect(await screen.findByTestId('page-projects')).toBeInTheDocument();
    expect(api.callsTo('/v1/orgs')[0]?.body).toEqual({
      name: 'Café Ops',
      slug: 'cafe-ops',
    });
    expect(currentUrl()).toBe('/o/cafe-ops?view=projects');
    expect(
      screen.getByRole('option', { name: 'Café Ops' })
    ).toBeInTheDocument();
  });

  it('waits for a new org the list does not hold yet', async () => {
    const api = new FakeApi({ orgs: [] });
    api.staleReads = 1;
    openConsole('/', api);
    await screen.findByRole('heading', { name: 'Create your first org' });
    fill('Name', 'Acme');
    press('Create org');

    expect(await screen.findByTestId('page-projects')).toBeInTheDocument();
    expect(api.callsTo('/v1/orgs')).toHaveLength(1);
  });

  it('refuses a malformed short name before calling the API', async () => {
    const api = new FakeApi();
    openConsole('/orgs/new', api);
    await screen.findByRole('heading', { name: 'Create an org' });
    fill('Name', 'Acme');
    fill('Short name', '-a');
    press('Create org');
    expect(await screen.findByText(SLUG_RULES)).toBeInTheDocument();
    expect(api.callsTo('/v1/orgs')).toEqual([]);
  });

  it('offers a retry when the orgs cannot be read', async () => {
    const api = new FakeApi();
    api.orgsRefused = true;
    openConsole('/', api);
    const retry = await screen.findByRole('button', { name: 'Try again' });
    api.orgsRefused = false;
    fireEvent.click(retry);
    expect(await screen.findByTestId('page-logs')).toBeInTheDocument();
  });
});

describe('account screens', () => {
  it('refuses wrong credentials without saying which was wrong', async () => {
    openConsole('/login', new FakeApi({ signedIn: false }));
    await signIn('wrong');
    expect(await screen.findByText(CREDENTIALS_REFUSED)).toBeInTheDocument();
  });

  it('offers a new link to an unverified user', async () => {
    const api = new FakeApi({ signedIn: false });
    api.verified = false;
    openConsole('/login', api);
    await signIn(FAKE_PASSWORD);
    expect(await screen.findByText(VERIFY_FIRST)).toBeInTheDocument();
    press('Send a new link');
    await waitFor(() => {
      expect(api.callsTo('/api/auth/verify-email')[0]?.body).toMatchObject({
        email: FAKE_EMAIL,
      });
    });
  });

  it('asks a new user to check their email', async () => {
    openConsole('/register', new FakeApi({ signedIn: false }));
    await screen.findByRole('heading', { name: 'Create an account' });
    fill('Email', 'new@example.test');
    fill('Password', FAKE_PASSWORD);
    press('Create account');
    expect(await screen.findByText(CHECK_YOUR_EMAIL)).toBeInTheDocument();
  });

  it('verifies an address from its link, then asks to sign in', async () => {
    openConsole(
      `/verify-email?token=${FAKE_LINK_TOKEN}`,
      new FakeApi({ signedIn: false })
    );
    expect(
      await screen.findByText(/^Your email address is verified/)
    ).toBeInTheDocument();
    expect(window.location.pathname).toBe('/login');
  });

  it('says why a verification link was refused', async () => {
    openConsole('/verify-email?token=old', new FakeApi({ signedIn: false }));
    expect(await screen.findByText(INVALID_LINK)).toBeInTheDocument();
  });

  it('requests a reset link without saying whether an account exists', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole('/forgot-password', api);
    await screen.findByRole('heading', { name: 'Reset your password' });
    fill('Email', 'nobody@example.test');
    press('Send a reset link');
    expect(await screen.findByText(RESET_REQUESTED)).toBeInTheDocument();
    expect(api.callsTo('/api/auth/reset')).toHaveLength(1);
  });

  it('changes a password from its link once both entries match', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole(`/reset-password?token=${FAKE_LINK_TOKEN}`, api);
    await screen.findByRole('heading', { name: 'Choose a new password' });
    fill('New password', FAKE_PASSWORD);
    fill('Repeat the new password', 'different');
    press('Change password');
    expect(await screen.findByText(PASSWORDS_DIFFER)).toBeInTheDocument();
    expect(api.callsTo('/api/auth/reset/confirm')).toEqual([]);

    fill('Repeat the new password', FAKE_PASSWORD);
    press('Change password');
    expect(
      await screen.findByText(/^Your password is changed/)
    ).toBeInTheDocument();
  });
});
