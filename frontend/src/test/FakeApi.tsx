/**
 * An in-memory Spanwake API for the console's tests: the identity routes, the
 * signed-in user's orgs and projects, behind a fake `fetch` that real clients
 * run over.
 *
 * @packageDocumentation
 */

import type { AuthClient } from '@webbpulse/auth';
import { render } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { createConsoleAuth } from '../account/session';
import { isRecord } from '../api/decode';
import { connectConsole } from '../connect';
import { Root } from '../Root';
import type { Call } from './scriptedFetch';

/** The origin the fake answers on. */
const BASE_URL = 'https://api.example.test';

/** The account the fake accepts. */
export const FAKE_EMAIL = 'ada@example.test';

/** The password of {@link FAKE_EMAIL}. */
export const FAKE_PASSWORD = 'a long enough fake password';

/** The token the fake accepts in a verification or reset link. */
export const FAKE_LINK_TOKEN = 'fake-link-token';

/** The refusal the fake gives any other link token. */
export const INVALID_LINK = 'This link is no longer valid.';

/** An org the fake user owns. */
export const ORG_A = {
  org_id: '01JABCDEFGHJKMNPQRSTVWXYZ0',
  slug: 'acme',
  name: 'Acme',
  status: 'active',
  role: 'owner',
};

/** Another org the fake user owns. */
export const ORG_B = {
  org_id: '01JABCDEFGHJKMNPQRSTVWXYZ1',
  slug: 'globex',
  name: 'Globex',
  status: 'active',
  role: 'owner',
};

/** A well-formed org id the fake user is not a member of. */
export const OTHER_ORG_ID = '01JABCDEFGHJKMNPQRSTVWXYZ2';

/** An org as the API answers it. */
export type FakeOrg = typeof ORG_A;

/**
 * Builds a JSON response.
 *
 * @param status - The HTTP status.
 * @param body - The JSON body.
 * @returns The response.
 */
function json(status: number, body: unknown): Response {
  return Response.json(body, { status });
}

/**
 * Builds a refusal in the shared error envelope.
 *
 * @param status - The HTTP status.
 * @param code - The error code.
 * @param message - The message.
 * @returns The response.
 */
function refusal(status: number, code: string, message: string): Response {
  return json(status, {
    success: false,
    status,
    message,
    request_id: 'fake-request',
    error_code: code,
  });
}

/** The fake API and the session it holds. */
export class FakeApi {
  /** The user's orgs. */
  orgs: FakeOrg[];
  /** Whether the refresh cookie is live. */
  signedIn: boolean;
  /** Whether the account's address has been verified. */
  verified = true;
  /** The account the browser's session belongs to, or null to name none. */
  account: string | null = 'user-1';
  /** Whether signing up signs the new account in straight away. */
  signUpSignsIn = false;
  /** How many times the console asked to be loaded afresh. */
  reloads = 0;
  /** Whether reading the user's orgs is refused. */
  orgsRefused = false;
  /** Every request, in order. */
  readonly calls: Call[] = [];
  /** The session under test. */
  readonly auth: AuthClient;
  /** How many tokens have been issued. */
  private issued = 0;

  /**
   * Builds the fake.
   *
   * @param options - Whether a session is held, and the user's orgs.
   */
  constructor({
    signedIn = true,
    orgs = [ORG_A, ORG_B],
  }: { signedIn?: boolean; orgs?: FakeOrg[] } = {}) {
    this.signedIn = signedIn;
    this.orgs = orgs;
    this.auth = createConsoleAuth({
      baseUrl: BASE_URL,
      disableProactiveRefresh: true,
      clientOptions: { fetch: this.fetch, retries: 0 },
      reload: () => {
        this.reloads += 1;
      },
    });
  }

  /**
   * Finds the requests made to a path.
   *
   * @param path - The path, without a query string.
   * @returns The matching requests.
   */
  callsTo(path: string): Call[] {
    return this.calls.filter((call) => new URL(call.url).pathname === path);
  }

  /**
   * Issues an access token.
   *
   * @returns The response.
   */
  private issue(): Response {
    this.issued += 1;
    this.signedIn = true;
    const claims = btoa(
      JSON.stringify({
        ...(this.account === null ? {} : { sub: this.account }),
        jti: String(this.issued),
      })
    ).replace(/=+$/, '');
    return json(200, {
      access_token: `fake.${claims}.unsigned`,
      token_type: 'Bearer',
      expires_in: 900,
    });
  }

  /**
   * Answers one request.
   *
   * @param call - The recorded request.
   * @returns The response.
   */
  private answer(call: Call): Response {
    const body = isRecord(call.body) ? call.body : {};
    const path = new URL(call.url).pathname;
    switch (path) {
      case '/api/auth/refresh':
        return this.signedIn
          ? this.issue()
          : refusal(401, 'NO_SESSION', 'No session.');
      case '/api/auth/login':
        if (
          body['email'] !== FAKE_EMAIL ||
          body['password'] !== FAKE_PASSWORD
        ) {
          return refusal(401, 'INVALID_CREDENTIALS', 'Invalid credentials.');
        }
        return this.verified
          ? this.issue()
          : refusal(403, 'EMAIL_VERIFICATION_REQUIRED', 'Verify first.');
      case '/api/auth/register':
        return this.signUpSignsIn
          ? this.issue()
          : refusal(403, 'EMAIL_VERIFICATION_REQUIRED', 'Verify first.');
      case '/api/auth/verify-email':
        return json(200, { sent: true });
      case '/api/auth/verify-email/confirm':
        return body['token'] === FAKE_LINK_TOKEN
          ? json(200, { verified: true, user_id: 'user-1' })
          : refusal(400, 'INVALID_LINK', INVALID_LINK);
      case '/api/auth/reset':
        return json(200, { sent: true });
      case '/api/auth/reset/confirm':
        return body['token'] === FAKE_LINK_TOKEN
          ? json(200, { reset: true })
          : refusal(400, 'INVALID_LINK', INVALID_LINK);
      case '/api/auth/logout':
        this.signedIn = false;
        return new Response(null, { status: 204 });
      case '/v1/me':
        return this.orgsRefused
          ? refusal(403, 'FORBIDDEN', 'Refused.')
          : json(200, {
              id: 'user-1',
              email: FAKE_EMAIL,
              display_name: 'Ada',
              orgs: this.orgs,
            });
      case '/v1/orgs': {
        const org: FakeOrg = {
          ...ORG_A,
          name: String(body['name']),
          slug: String(body['slug']),
        };
        this.orgs = [...this.orgs, org];
        return json(201, { ...org, created_at: '2026-12-27T00:00:00Z' });
      }
      default:
        return path.endsWith('/projects') || path.endsWith('/catalog')
          ? json(200, { items: [], next_cursor: null })
          : json(404, { detail: 'Not found' });
    }
  }

  /**
   * Records a request and answers it.
   *
   * @param input - The URL or request.
   * @param init - The request options.
   * @returns The response.
   */
  readonly fetch: typeof globalThis.fetch = (input, init) => {
    const call: Call = {
      url: input instanceof Request ? input.url : String(input),
      method: init?.method ?? 'GET',
      authorization: new Headers(init?.headers).get('Authorization'),
      body: typeof init?.body === 'string' ? JSON.parse(init.body) : null,
    };
    this.calls.push(call);
    return Promise.resolve(this.answer(call));
  };
}

/**
 * Opens the whole console at a URL over a fake API.
 *
 * @param url - The path and query string.
 * @param api - The fake API.
 */
export function openConsole(url: string, api: FakeApi): void {
  window.history.replaceState(null, '', url);
  render(
    <BrowserRouter>
      <Root
        {...connectConsole({
          baseUrl: BASE_URL,
          auth: api.auth,
          fetchImpl: api.fetch,
        })}
      />
    </BrowserRouter>
  );
}
