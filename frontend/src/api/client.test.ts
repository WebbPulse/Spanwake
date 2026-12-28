import { describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  createApiRequester,
  createQueryClient,
  NotSignedInError,
  QueryFailedError,
  readAllPages,
} from './client';
import { DecodeError } from './decode';
import { scriptedFetch } from '../test/scriptedFetch';

const QUERY_ID = 'f'.repeat(32);
const noSleep = () => Promise.resolve();
const signal = new AbortController().signal;

describe('createApiRequester', () => {
  it.each([
    { method: 'GET' as const, body: undefined },
    { method: 'POST' as const, body: { name: 'Acme', slug: 'acme' } },
    { method: 'DELETE' as const, body: undefined },
  ])('sends cookies with a $method', async ({ method, body }) => {
    const { fetchImpl, calls } = scriptedFetch([[200, {}]]);
    const request = createApiRequester({
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    });

    await request('/v1/orgs', { method, body, signal }, (value) => value);

    expect(calls).toEqual([
      {
        url: 'https://api.example/v1/orgs',
        method,
        authorization: 'Bearer tok',
        credentials: 'include',
        body: body ?? null,
      },
    ]);
  });

  it('sends cookies again when it repeats a call with a renewed token', async () => {
    const { fetchImpl, calls } = scriptedFetch([
      [401, {}],
      [200, {}],
    ]);
    const request = createApiRequester({
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('old'),
      refreshAccessToken: () => Promise.resolve('new'),
      fetch: fetchImpl,
    });

    await request('/v1/orgs', { method: 'GET', signal }, (value) => value);

    expect(
      calls.map((call) => [call.authorization, call.credentials])
    ).toEqual([
      ['Bearer old', 'include'],
      ['Bearer new', 'include'],
    ]);
  });
});

describe('createQueryClient', () => {
  it('starts a log search with the bearer token and polls it to success', async () => {
    const { fetchImpl, calls } = scriptedFetch([
      [202, { query_id: QUERY_ID, shape: 'log_search', state: 'queued' }],
      [
        200,
        {
          query_id: QUERY_ID,
          shape: 'log_search',
          state: 'running',
          bytes_scanned: 0,
        },
      ],
      [
        200,
        {
          query_id: QUERY_ID,
          shape: 'log_search',
          state: 'succeeded',
          bytes_scanned: 42,
          error: null,
        },
      ],
    ]);
    const sleep = vi.fn(noSleep);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example/',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
      sleep,
    });
    const body = {
      time_range: {
        start: '2026-12-26T00:00:00.000Z',
        end: '2026-12-26T01:00:00.000Z',
      },
      filter: {
        services: ['api'],
        environments: [],
        severities: ['ERROR' as const],
        text: 'boom',
      },
      limit: 1000,
    };

    const started = await client.startLogSearch(body, signal);
    const status = await client.waitForQuery(started.queryId, signal);

    expect(status).toEqual({
      queryId: QUERY_ID,
      shape: 'log_search',
      state: 'succeeded',
      bytesScanned: 42,
      error: null,
    });
    expect(calls.map((call) => `${call.method} ${call.url}`)).toEqual([
      'POST https://api.example/v1/orgs/org%2F1/query/logs',
      `GET https://api.example/v1/orgs/org%2F1/query/${QUERY_ID}`,
      `GET https://api.example/v1/orgs/org%2F1/query/${QUERY_ID}`,
    ]);
    expect(calls[0]?.authorization).toBe('Bearer tok');
    expect(calls[0]?.body).toEqual(body);
    expect(sleep).toHaveBeenCalledTimes(1);
  });

  it('starts a trace search and reads its traces', async () => {
    const { fetchImpl, calls } = scriptedFetch([
      [202, { query_id: QUERY_ID, shape: 'trace_search', state: 'queued' }],
      [
        200,
        {
          shape: 'trace_search',
          items: [
            {
              trace_id: 'a'.repeat(32),
              root_service: 'checkout',
              root_operation: 'GET /cart',
              start_unix_nano: 1000,
              duration_ns: 200,
              span_count: 3,
              error_count: 1,
            },
          ],
          next_page_token: 'p2',
        },
      ],
    ]);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    });
    const body = {
      time_range: {
        start: '2026-12-26T00:00:00.000Z',
        end: '2026-12-26T01:00:00.000Z',
      },
      filter: {
        services: ['checkout'],
        environments: [],
        operations: [],
        min_duration_ns: null,
        max_duration_ns: null,
        error: true as const,
      },
      sort: 'slowest' as const,
      limit: 1000,
    };

    const started = await client.startTraceSearch(body, signal);
    const page = await client.readTraceSearchPage(
      started.queryId,
      null,
      100,
      signal
    );

    expect(calls[0]).toMatchObject({
      method: 'POST',
      url: 'https://api.example/v1/orgs/org%2F1/query/trace-search',
      body,
    });
    expect(page).toEqual({
      items: [
        {
          traceId: 'a'.repeat(32),
          rootService: 'checkout',
          rootOperation: 'GET /cart',
          startUnixNano: 1000,
          durationNs: 200,
          spanCount: 3,
          errorCount: 1,
        },
      ],
      nextPageToken: 'p2',
    });
  });

  it('reads result pages with the page token and size', async () => {
    const { fetchImpl, calls } = scriptedFetch([
      [200, { shape: 'log_search', items: [], next_page_token: null }],
    ]);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    });

    await client.readLogPage(QUERY_ID, 'next-1', 50, signal);

    expect(calls[0]?.url).toBe(
      `https://api.example/v1/orgs/org%2F1/query/${QUERY_ID}/results?page_size=50&page_token=next-1`
    );
  });

  it('sends nothing when there is no access token', async () => {
    const { fetchImpl, calls } = scriptedFetch([]);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve(null),
      fetch: fetchImpl,
    });

    const error: unknown = await client
      .readLogPage(QUERY_ID, null, 50, signal)
      .catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(NotSignedInError);
    expect(calls).toEqual([]);
  });

  it('raises the API detail on an error status', async () => {
    const { fetchImpl } = scriptedFetch([
      [401, { detail: 'A valid bearer token is required.' }],
    ]);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    });

    const error: unknown = await client
      .waitForQuery(QUERY_ID, signal)
      .catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 401,
      message: 'A valid bearer token is required.',
    });
  });

  it('raises the engine error when a query fails', async () => {
    const { fetchImpl } = scriptedFetch([
      [
        200,
        {
          query_id: QUERY_ID,
          shape: 'trace',
          state: 'failed',
          bytes_scanned: 0,
          error: 'scan limit hit',
        },
      ],
    ]);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    });

    await expect(client.waitForQuery(QUERY_ID, signal)).rejects.toEqual(
      new QueryFailedError('scan limit hit')
    );
  });

  it('refuses a results page of the wrong shape', async () => {
    const { fetchImpl } = scriptedFetch([
      [200, { shape: 'trace', items: [], next_page_token: null }],
    ]);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    });

    await expect(
      client.readLogPage(QUERY_ID, null, 10, signal)
    ).rejects.toBeInstanceOf(DecodeError);
  });

  it('decodes spans, including their events and links', async () => {
    const span = {
      timestamp_unix_nano: 10,
      duration_ns: 5,
      service: 'api',
      environment: '',
      trace_id: 'a'.repeat(32),
      span_id: '1'.repeat(16),
      parent_span_id: '',
      name: 'GET /',
      status: 'error',
      attributes: {},
      resource: {},
      events: [
        {
          timestamp_unix_nano: 12,
          name: 'exception',
          attributes: { 'exception.type': 'ValueError' },
        },
      ],
      links: [
        {
          trace_id: 'b'.repeat(32),
          span_id: '2'.repeat(16),
          trace_state: '',
          attributes: {},
        },
      ],
    };
    const { fetchImpl } = scriptedFetch([
      [200, { shape: 'trace', items: [span], next_page_token: null }],
    ]);
    const client = createQueryClient('org/1', {
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    });

    const page = await client.readTracePage(QUERY_ID, null, 10, signal);

    expect(page.items[0]).toMatchObject({
      kind: 'unspecified',
      statusMessage: '',
      events: [
        { name: 'exception', attributes: { 'exception.type': 'ValueError' } },
      ],
      links: [{ traceId: 'b'.repeat(32), spanId: '2'.repeat(16) }],
    });
  });
});

describe('readAllPages', () => {
  it('follows page tokens to the end', async () => {
    const pages = new Map([
      ['', { items: [1, 2], nextPageToken: 'b' }],
      ['b', { items: [3], nextPageToken: null }],
    ]);
    const read = vi.fn((token: string | null) => {
      const page = pages.get(token ?? '');
      return page === undefined
        ? Promise.reject(new Error('bad token'))
        : Promise.resolve(page);
    });

    await expect(readAllPages(read, signal)).resolves.toEqual([1, 2, 3]);
    expect(read).toHaveBeenCalledTimes(2);
  });
});
