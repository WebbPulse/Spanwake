import { describe, expect, it } from 'vitest';
import { createApiRequester } from '../api/client';
import { DecodeError } from '../api/decode';
import { scriptedFetch } from '../test/scriptedFetch';
import { createErrorGroupsClient } from './client';
import { DEFAULT_ERROR_SEARCH } from './filters';

const GROUP_ID = '1'.repeat(32);
const signal = new AbortController().signal;
const GROUP = {
  group_id: GROUP_ID,
  project_id: 'prj_1',
  signal: 'spans',
  exception_type: 'TimeoutError',
  title: 'TimeoutError: slow',
  culprit: 'payments',
  state: 'unresolved',
  event_count: 3,
  first_seen: '2026-12-20T10:00:00Z',
  last_seen: '2026-12-27T09:30:00Z',
  services: ['checkout'],
  environments: ['production'],
};

/**
 * Builds a client over scripted answers.
 *
 * @param body - The one answer's body.
 * @returns The client and the calls it makes.
 */
function clientAnswering(body: unknown) {
  const { fetchImpl, calls } = scriptedFetch([[200, body]]);
  const client = createErrorGroupsClient(
    createApiRequester({
      baseUrl: 'https://api.example',
      getAccessToken: () => Promise.resolve('tok'),
      fetch: fetchImpl,
    })
  );
  return { client, calls };
}

describe('createErrorGroupsClient', () => {
  it('lists the first page with the filters in use', async () => {
    const { client, calls } = clientAnswering({
      items: [GROUP],
      next_cursor: 'c2',
      total: 90,
      total_is_lower_bound: true,
    });

    const page = await client.listGroups(
      'org/1',
      { ...DEFAULT_ERROR_SEARCH, service: 'a&b' },
      null,
      signal
    );

    expect(page).toMatchObject({
      nextCursor: 'c2',
      total: 90,
      totalIsLowerBound: true,
    });
    expect(page.items[0]?.eventCount).toBe(3);
    const url = new URL(calls[0]?.url ?? '');
    expect(url.pathname).toBe('/v1/orgs/org%2F1/error-groups');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      state: 'unresolved',
      service: 'a&b',
      sort: 'last_seen',
      limit: '50',
    });
  });

  it('asks for every state and a later page', async () => {
    const { client, calls } = clientAnswering({
      items: [],
      next_cursor: null,
      total: null,
      total_is_lower_bound: false,
    });

    await client.listGroups(
      'org',
      { ...DEFAULT_ERROR_SEARCH, state: null },
      'c2',
      signal
    );

    const { searchParams } = new URL(calls[0]?.url ?? '');
    expect(searchParams.has('state')).toBe(false);
    expect(searchParams.get('cursor')).toBe('c2');
  });

  it('changes a group’s state with PATCH', async () => {
    const { client, calls } = clientAnswering({ ...GROUP, state: 'resolved' });

    const changed = await client.setState('org', GROUP_ID, 'resolved', signal);

    expect(changed.state).toBe('resolved');
    expect(calls[0]).toMatchObject({
      url: `https://api.example/v1/orgs/org/error-groups/${GROUP_ID}`,
      method: 'PATCH',
      body: { state: 'resolved' },
    });
  });

  it('reads one group with its latest event and breakdowns', async () => {
    const { client, calls } = clientAnswering({
      ...GROUP,
      sample: {
        timestamp: '2026-12-27T09:30:00Z',
        trace_id: '',
        span_id: '',
        service: 'checkout',
        environment: '',
        release: '',
        message: 'slow',
        stacktrace: '',
        event_id: '',
        frames: [
          {
            module: 'm',
            function: 'f',
            filename: 'm.py',
            lineno: null,
            in_app: true,
          },
        ],
        tags: { region: 'west' },
      },
      release_counts: {
        values: [{ value: '1.0', count: 2, last_seen: GROUP.last_seen }],
        other: 1,
      },
      environment_counts: { values: [], other: 0 },
    });

    const detail = await client.readGroup('org', GROUP_ID, signal);

    expect(detail).toMatchObject({
      groupId: GROUP_ID,
      sample: { frames: [{ lineno: null, inApp: true }] },
      releases: { values: [{ value: '1.0', count: 2 }], other: 1 },
    });
    expect(calls[0]).toMatchObject({
      url: `https://api.example/v1/orgs/org/error-groups/${GROUP_ID}`,
      method: 'GET',
    });
  });

  it('reads hourly counts', async () => {
    const hour = '2026-12-27T09:00:00Z';
    const { client, calls } = clientAnswering({
      group_id: GROUP_ID,
      hours: [{ hour, count: 2 }],
    });

    expect(await client.readHourly('org', GROUP_ID, 24, signal)).toEqual([
      { hour, count: 2 },
    ]);
    expect(calls[0]?.url).toContain(`/${GROUP_ID}/hourly?hours=24`);
  });

  it('refuses a group whose last seen is not an instant', async () => {
    const { client } = clientAnswering({ ...GROUP, last_seen: 'yesterday' });

    await expect(
      client.setState('org', GROUP_ID, 'ignored', signal)
    ).rejects.toBeInstanceOf(DecodeError);
  });
});
