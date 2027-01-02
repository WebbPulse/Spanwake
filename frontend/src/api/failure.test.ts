import { describe, expect, it, vi } from 'vitest';
import { scriptedFetch } from '../test/scriptedFetch';
import {
  createQueryClient,
  type ApiConnection,
  type QueryClient,
  type Sleep,
} from './client';
import { canRetry, classifyFailure, type ApiFailure } from './failure';

const QUERY_ID = 'f'.repeat(32);
const EMPTY_PAGE = { shape: 'log_search', items: [], next_page_token: null };
const signal = new AbortController().signal;

/**
 * Builds the error body the API answers with.
 *
 * @param status - The HTTP status.
 * @param message - The sentence the API wrote.
 * @returns The envelope.
 */
function envelope(status: number, message: string) {
  return { success: false, status, message, request_id: 'req-1' };
}

/**
 * Builds a query client over scripted answers.
 *
 * @param responses - The answers, in order.
 * @param options - Connection settings to override.
 * @returns The client, the calls it made and its sleep.
 */
function connect(
  responses: Parameters<typeof scriptedFetch>[0],
  options: Partial<ApiConnection> = {}
) {
  const { fetchImpl, calls } = scriptedFetch(responses);
  const sleep = vi.fn<Sleep>(() => Promise.resolve());
  const client = createQueryClient('org_1', {
    baseUrl: 'https://api.example',
    getAccessToken: () => Promise.resolve('old'),
    getAccountId: () => 'user-1',
    fetch: fetchImpl,
    sleep,
    ...options,
  });
  return { client, calls, sleep };
}

/**
 * Reads a page that is expected to fail.
 *
 * @param client - The client to read through.
 * @returns The classified failure.
 */
async function readFailure(client: QueryClient): Promise<ApiFailure> {
  const error: unknown = await client
    .readLogPage(QUERY_ID, null, 10, signal)
    .then(
      () => {
        throw new Error('The read succeeded.');
      },
      (caught: unknown) => caught
    );
  return classifyFailure(error);
}

describe('an expired session', () => {
  it('renews the token once and repeats the call', async () => {
    const refreshAccessToken = vi.fn(() => Promise.resolve('new'));
    const { client, calls } = connect(
      [
        [401, envelope(401, 'The token has expired.')],
        [200, EMPTY_PAGE],
      ],
      { refreshAccessToken }
    );

    await expect(
      client.readLogPage(QUERY_ID, null, 10, signal)
    ).resolves.toEqual({ items: [], nextPageToken: null });

    expect(refreshAccessToken).toHaveBeenCalledTimes(1);
    expect(calls.map((call) => call.authorization)).toEqual([
      'Bearer old',
      'Bearer new',
    ]);
  });

  it('uses a token another call already renewed', async () => {
    const refreshAccessToken = vi.fn(() => Promise.resolve('unused'));
    const getAccessToken = vi
      .fn(() => Promise.resolve('new'))
      .mockResolvedValueOnce('old');
    const { client, calls } = connect(
      [
        [401, null],
        [200, EMPTY_PAGE],
      ],
      { getAccessToken, refreshAccessToken }
    );

    await client.readLogPage(QUERY_ID, null, 10, signal);

    expect(refreshAccessToken).not.toHaveBeenCalled();
    expect(calls[1]?.authorization).toBe('Bearer new');
  });

  it('is unauthorized when the renewed token is refused too', async () => {
    const refreshAccessToken = vi.fn(() => Promise.resolve('new'));
    const { client, calls } = connect(
      [
        [401, null],
        [401, null],
      ],
      { refreshAccessToken }
    );

    expect(await readFailure(client)).toMatchObject({
      kind: 'unauthorized',
      expired: true,
    });
    expect(refreshAccessToken).toHaveBeenCalledTimes(1);
    expect(calls).toHaveLength(2);
  });

  it('is unauthorized when the session cannot be renewed', async () => {
    const { client, calls } = connect([[401, null]], {
      refreshAccessToken: () => Promise.resolve(null),
    });

    const failure = await readFailure(client);

    expect(failure).toMatchObject({ kind: 'unauthorized', expired: true });
    expect(canRetry(failure)).toBe(false);
    expect(calls).toHaveLength(1);
  });

  it('tells a visitor who never signed in apart', async () => {
    const { client } = connect([], {
      getAccessToken: () => Promise.resolve(null),
      getAccountId: () => null,
    });

    expect(await readFailure(client)).toMatchObject({
      kind: 'unauthorized',
      expired: false,
    });
  });
});

describe('a refused request', () => {
  it('is forbidden with the sentence the API wrote', async () => {
    const { client } = connect([
      [403, envelope(403, 'Your role cannot do this.')],
    ]);

    const failure = await readFailure(client);

    expect(failure).toEqual({
      kind: 'forbidden',
      message: 'Your role cannot do this.',
    });
    expect(canRetry(failure)).toBe(false);
  });

  it('is not found on a 404', async () => {
    const { client } = connect([[404, envelope(404, 'No such query.')]]);

    expect(await readFailure(client)).toEqual({
      kind: 'not_found',
      message: 'No such query.',
    });
  });

  it('is rejected with the reason on any other 4xx', async () => {
    const { client } = connect([
      [400, envelope(400, 'The page token is not valid.')],
    ]);

    expect(await readFailure(client)).toEqual({
      kind: 'rejected',
      message: 'The page token is not valid.',
    });
  });

  it('does not show a gateway body', async () => {
    const { client } = connect([[403, { message: 'Forbidden: arn:aws:x' }]]);

    expect((await readFailure(client)).message).toBe(
      'You do not have access to this.'
    );
  });
});

describe('a rate limit', () => {
  it('waits out a short Retry-After and repeats the read', async () => {
    const { client, calls, sleep } = connect([
      [429, null, { 'Retry-After': '3' }],
      [200, EMPTY_PAGE],
    ]);

    await client.readLogPage(QUERY_ID, null, 10, signal);

    expect(sleep).toHaveBeenCalledExactlyOnceWith(3000, signal);
    expect(calls).toHaveLength(2);
  });

  it('reports a long Retry-After at once', async () => {
    const { client, calls, sleep } = connect([
      [429, null, { 'Retry-After': '90' }],
    ]);

    expect(await readFailure(client)).toEqual({
      kind: 'rate_limited',
      retryAfterSeconds: 90,
      message: 'Too many requests. Wait 2 minutes, then try again.',
    });
    expect(sleep).not.toHaveBeenCalled();
    expect(calls).toHaveLength(1);
  });

  it('backs off without a Retry-After, then gives up', async () => {
    const { client, sleep } = connect([
      [429, null],
      [429, null],
      [429, null],
    ]);

    expect(await readFailure(client)).toMatchObject({
      kind: 'rate_limited',
      retryAfterSeconds: null,
    });
    expect(sleep.mock.calls.map(([ms]) => ms)).toEqual([1000, 2000]);
  });

  it('never repeats a request that starts work', async () => {
    const { client, calls } = connect([[429, null, { 'Retry-After': '1' }]]);

    await expect(
      client.startTrace({ trace_id: 'a', time_range: null }, signal)
    ).rejects.toMatchObject({ status: 429, retryAfterSeconds: 1 });
    expect(calls).toHaveLength(1);
  });
});

describe('a failure on the way or on the server', () => {
  it('is unavailable on a 5xx and hides the server text', async () => {
    const { client } = connect([[500, envelope(500, 'KeyError: tenant')]]);

    const failure = await readFailure(client);

    expect(failure.kind).toBe('unavailable');
    expect(failure.message).not.toContain('KeyError');
    expect(canRetry(failure)).toBe(true);
  });

  it('is a network failure when no answer arrives', async () => {
    const { client } = connect([], {
      fetch: () => Promise.reject(new TypeError('Failed to fetch')),
    });

    const failure = await readFailure(client);

    expect(failure.kind).toBe('network');
    expect(failure.message).not.toContain('Failed to fetch');
    expect(canRetry(failure)).toBe(true);
  });

  it('leaves a cancelled call as the abort it was', async () => {
    const controller = new AbortController();
    controller.abort();
    const { client } = connect([], {
      fetch: () => Promise.reject(new DOMException('stopped', 'AbortError')),
    });

    await expect(
      client.readLogPage(QUERY_ID, null, 10, controller.signal)
    ).rejects.toMatchObject({ name: 'AbortError' });
  });
});

describe('an unreadable answer', () => {
  it('is an invalid response and hides the decoder text', async () => {
    const { client } = connect([
      [200, { shape: 'log_search', items: 'none', next_page_token: null }],
    ]);

    const failure = await readFailure(client);

    expect(failure.kind).toBe('invalid_response');
    expect(failure.message).not.toContain('$.');
    expect(canRetry(failure)).toBe(false);
  });
});

describe('a query that does not finish', () => {
  it('says the range is too wide when it runs out of time', async () => {
    const { client } = connect(
      [
        [
          200,
          {
            query_id: QUERY_ID,
            shape: 'log_search',
            state: 'running',
            bytes_scanned: 0,
          },
        ],
      ],
      {}
    );
    const clock = vi.spyOn(Date, 'now').mockReturnValueOnce(0);

    const error: unknown = await client
      .waitForQuery(QUERY_ID, signal)
      .catch((caught: unknown) => caught);
    clock.mockRestore();

    const failure = classifyFailure(error);
    expect(failure).toMatchObject({ kind: 'query_failed', timedOut: true });
    expect(failure.message).toMatch(/time range is too wide/);
  });
});

describe('anything else', () => {
  it('never shows the text of an unknown error', () => {
    const failure = classifyFailure(new Error('x is undefined'));

    expect(failure).toEqual({
      kind: 'unexpected',
      message: 'Something went wrong. Try again.',
    });
  });
});
