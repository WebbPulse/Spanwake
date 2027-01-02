import { describe, expect, it, vi } from 'vitest';
import { ApiError, createApiRequester, NotSignedInError } from '../api/client';
import { scriptedFetch } from '../test/scriptedFetch';
import { FAKE_SECRET } from '../test/projectFixtures';
import { createProjectsClient } from './client';

const signal = new AbortController().signal;

const PROJECT_BODY = {
  project_id: 'prj_checkout',
  name: 'checkout-api',
  sentry_project_id: 42,
  daily_quota_bytes: null,
  created_at: '2026-12-20T10:00:00Z',
  otlp_endpoint: 'https://ingest.example.test',
  dsn_template: 'https://{public_key}@ingest.example.test/42',
};

const KEY_BODY = {
  key_id: 'key_1',
  name: 'production-web',
  prefix: 'feedfa',
  key_format: 'hex32',
  scopes: ['ingest:write'],
  owner_id: 'prj_checkout',
  kind: 'user',
  created_at: '2026-12-21T09:30:00Z',
  expires_at: null,
  last_used_at: '',
  revoked_at: '',
};

/**
 * Builds a projects client over a scripted fetch.
 *
 * @param responses - The status and body of each response.
 * @returns The client and the calls it made.
 */
function clientWith(responses: readonly (readonly [number, unknown])[]) {
  const { fetchImpl, calls } = scriptedFetch(responses);
  const client = createProjectsClient(
    createApiRequester({
      baseUrl: 'https://api.example.test/',
      getAccessToken: () => Promise.resolve('fake-token'),
      getAccountId: () => 'user-1',
      fetch: fetchImpl,
    })
  );
  return { client, calls };
}

describe('createProjectsClient', () => {
  it('lists an org’s projects page by page with the bearer token', async () => {
    const { client, calls } = clientWith([
      [200, { items: [PROJECT_BODY], next_cursor: 'c2' }],
      [200, { items: [], next_cursor: null }],
    ]);

    const first = await client.listProjects('org_1', null, signal);
    const second = await client.listProjects('org_1', 'c2', signal);

    expect(first.items[0]?.dsnTemplate).toBe(PROJECT_BODY.dsn_template);
    expect(first.nextCursor).toBe('c2');
    expect(second.nextCursor).toBeNull();
    expect(calls.map((call) => call.url)).toEqual([
      'https://api.example.test/v1/orgs/org_1/projects',
      'https://api.example.test/v1/orgs/org_1/projects?cursor=c2',
    ]);
    expect(calls[0]?.authorization).toBe('Bearer fake-token');
  });

  it('creates a project by name', async () => {
    const { client, calls } = clientWith([[201, PROJECT_BODY]]);

    const project = await client.createProject('org_1', 'checkout-api', signal);

    expect(project.projectId).toBe('prj_checkout');
    expect(calls[0]).toMatchObject({
      method: 'POST',
      body: { name: 'checkout-api' },
    });
  });

  it('mints a hex ingest key and returns its one-time secret', async () => {
    const { client, calls } = clientWith([
      [201, { ...KEY_BODY, secret: FAKE_SECRET }],
    ]);

    const minted = await client.mintKey(
      'org_1',
      'prj_checkout',
      'production-web',
      signal
    );

    expect(minted.secret).toBe(FAKE_SECRET);
    expect(calls[0]).toMatchObject({
      url: 'https://api.example.test/v1/orgs/org_1/projects/prj_checkout/api-keys',
      method: 'POST',
      body: {
        name: 'production-web',
        scopes: ['ingest:write'],
        key_format: 'hex32',
      },
    });
  });

  it('rotates with no grace and revokes with an empty 204', async () => {
    const { client, calls } = clientWith([
      [201, { ...KEY_BODY, key_id: 'key_2', secret: FAKE_SECRET }],
      [204, null],
    ]);

    const rotated = await client.rotateKey(
      'org_1',
      'prj_checkout',
      'key_1',
      signal
    );
    await client.revokeKey('org_1', 'prj_checkout', 'key_2', signal);

    expect(rotated.keyId).toBe('key_2');
    expect(calls.map((call) => [call.method, call.url, call.body])).toEqual([
      [
        'POST',
        'https://api.example.test/v1/orgs/org_1/projects/prj_checkout/api-keys/key_1/rotate',
        { grace_seconds: 0 },
      ],
      [
        'DELETE',
        'https://api.example.test/v1/orgs/org_1/projects/prj_checkout/api-keys/key_2',
        null,
      ],
    ]);
  });

  it('reads the message of a structured refusal', async () => {
    const { client } = clientWith([
      [
        403,
        {
          detail: {
            message: 'Only owners and admins may mint keys.',
            error_code: 'forbidden',
          },
        },
      ],
    ]);

    const failure = client.mintKey('org_1', 'prj_checkout', '', signal);

    await expect(failure).rejects.toBeInstanceOf(ApiError);
    await expect(failure).rejects.toThrow(
      'Only owners and admins may mint keys.'
    );
  });

  it('sends nothing without an access token', async () => {
    const fetchImpl = vi.fn<typeof fetch>();
    const client = createProjectsClient(
      createApiRequester({
        baseUrl: 'https://api.example.test',
        getAccessToken: () => Promise.resolve(null),
        getAccountId: () => null,
        fetch: fetchImpl,
      })
    );

    await expect(
      client.listProjects('org_1', null, signal)
    ).rejects.toBeInstanceOf(NotSignedInError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
