import { AccountChangedError } from '@webbpulse/api-client';
import { describe, expect, it, vi } from 'vitest';
import { scriptedFetch } from '../test/scriptedFetch';
import {
  createApiRequester,
  type ApiConnection,
  type ApiRequestInit,
} from './client';
import { canRetry, classifyFailure } from './failure';

const { signal } = new AbortController();

/** The writes the console makes, and a read. */
const METHODS: readonly ApiRequestInit['method'][] = ['GET', 'POST', 'DELETE'];

/**
 * Builds a requester whose signed-in account the test can change.
 *
 * @param responses - The scripted responses.
 * @param options - Connection settings to override.
 * @returns The session, the calls made and a function that sends one call.
 */
function connect(
  responses: Parameters<typeof scriptedFetch>[0],
  options: Partial<ApiConnection> = {}
) {
  const session: { account: string | null } = { account: 'user-1' };
  const { fetchImpl, calls } = scriptedFetch(responses);
  const request = createApiRequester({
    baseUrl: 'https://api.example',
    getAccessToken: () =>
      Promise.resolve(
        session.account === null ? null : `token-of-${session.account}`
      ),
    getAccountId: () => session.account,
    fetch: fetchImpl,
    ...options,
  });
  const send = (method: ApiRequestInit['method'] = 'GET') =>
    request('/v1/things', { method, signal }, (value) => value);
  return { session, calls, send };
}

describe('a call whose account changes', () => {
  it.each(METHODS)('is not sent after the wait for a token: %s', async (m) => {
    const { session, calls, send } = connect([[200, {}]]);

    const sent = send(m);
    session.account = 'user-2';

    await expect(sent).rejects.toBeInstanceOf(AccountChangedError);
    expect(calls).toEqual([]);
  });

  it('is not repeated after a rate limit wait', async () => {
    const { session, calls, send } = connect(
      [
        [429, null],
        [200, {}],
      ],
      {
        sleep: () => {
          session.account = 'user-2';
          return Promise.resolve();
        },
      }
    );

    await expect(send()).rejects.toBeInstanceOf(AccountChangedError);
    expect(calls).toHaveLength(1);
  });

  it('is tied to the account of its first token when none was known', async () => {
    const { session, calls, send } = connect(
      [
        [429, null],
        [200, {}],
      ],
      {
        getAccessToken: () => {
          session.account ??= 'user-1';
          return Promise.resolve(`token-of-${session.account}`);
        },
        sleep: () => {
          session.account = 'user-2';
          return Promise.resolve();
        },
      }
    );
    session.account = null;

    await expect(send()).rejects.toBeInstanceOf(AccountChangedError);
    expect(calls.map((call) => call.authorization)).toEqual([
      'Bearer token-of-user-1',
    ]);
  });

  it.each(METHODS)(
    'is not replayed when the renewal answers for another account: %s',
    async (method) => {
      const { session, calls, send } = connect(
        [
          [401, null],
          [200, {}],
        ],
        {
          refreshAccessToken: () => {
            session.account = 'user-2';
            return Promise.resolve('token-of-user-2');
          },
        }
      );

      await expect(send(method)).rejects.toBeInstanceOf(AccountChangedError);
      expect(calls).toHaveLength(1);
    }
  );

  it.each(METHODS)(
    'neither renews nor replays once another account is in: %s',
    async (method) => {
      const refreshAccessToken = vi.fn(() => Promise.resolve('unused'));
      const calls: string[] = [];
      const { session, send } = connect([], {
        getAccessToken: () => Promise.resolve('one token throughout'),
        refreshAccessToken,
        fetch: () => {
          calls.push(String(session.account));
          session.account = 'user-2';
          return Promise.resolve(new Response(null, { status: 401 }));
        },
      });

      await expect(send(method)).rejects.toBeInstanceOf(AccountChangedError);
      expect(refreshAccessToken).not.toHaveBeenCalled();
      expect(calls).toEqual(['user-1']);
    }
  );

  it('fails without offering to send it again', async () => {
    const { session, send } = connect([]);
    const sent = send();
    session.account = 'user-2';
    const failure = classifyFailure(
      await sent.catch((error: unknown) => error)
    );

    expect(failure).toMatchObject({ kind: 'unauthorized', expired: true });
    expect(canRetry(failure)).toBe(false);
  });
});

describe('a call whose account stays the same', () => {
  it.each(METHODS)('is replayed once after a renewal: %s', async (method) => {
    const { calls, send } = connect(
      [
        [401, null],
        [200, { ok: true }],
      ],
      {
        refreshAccessToken: () => Promise.resolve('renewed'),
      }
    );

    await expect(send(method)).resolves.toEqual({ ok: true });
    expect(calls.map((call) => call.authorization)).toEqual([
      'Bearer token-of-user-1',
      'Bearer renewed',
    ]);
  });
});
