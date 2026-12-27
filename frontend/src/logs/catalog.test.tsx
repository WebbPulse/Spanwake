import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { ApiError, createApiRequester } from '../api/client';
import { makeCatalogClient, makeCatalogPage } from '../test/catalogFixtures';
import { scriptedFetch } from '../test/scriptedFetch';
import {
  CatalogClientContext,
  createCatalogClient,
  useLogFacets,
  type CatalogClient,
} from './catalog';

const signal = new AbortController().signal;

/**
 * Builds a catalog client over a scripted fetch.
 *
 * @param responses - The status and body of each response.
 * @returns The client and the calls it made.
 */
function clientWith(responses: readonly (readonly [number, unknown])[]) {
  const { fetchImpl, calls } = scriptedFetch(responses);
  const client = createCatalogClient(
    createApiRequester({
      baseUrl: 'https://api.example.test/',
      getAccessToken: () => Promise.resolve('fake-token'),
      fetch: fetchImpl,
    })
  );
  return { client, calls };
}

/**
 * Reads the facets of an org through a client.
 *
 * @param client - The catalog client.
 * @param orgId - The org, or null.
 * @returns The rendered hook.
 */
function renderFacets(client: CatalogClient, orgId: string | null) {
  return renderHook((id: string | null) => useLogFacets(id), {
    initialProps: orgId,
    wrapper: ({ children }: { readonly children: ReactNode }) => (
      <CatalogClientContext value={client}>{children}</CatalogClientContext>
    ),
  });
}

describe('createCatalogClient', () => {
  it('reads one kind of an org’s catalog with the bearer token', async () => {
    const { client, calls } = clientWith([
      [
        200,
        {
          items: [
            {
              kind: 'service',
              value: 'checkout',
              service: null,
              last_seen: '2026-12-26T12:00:00Z',
            },
          ],
          next_cursor: 'c2',
          total: null,
          total_is_lower_bound: false,
        },
      ],
    ]);

    await expect(
      client.listCatalog('org_1', 'service', signal)
    ).resolves.toEqual(makeCatalogPage('service', ['checkout'], 'c2'));

    expect(calls).toEqual([
      {
        url: 'https://api.example.test/v1/orgs/org_1/catalog?kind=service&limit=500&include_total=false',
        method: 'GET',
        authorization: 'Bearer fake-token',
        body: null,
      },
    ]);
  });

  it('rejects an entry of a kind it does not know', async () => {
    const { client } = clientWith([
      [
        200,
        {
          items: [
            { kind: 'host', value: 'a', service: null, last_seen: 'now' },
          ],
          next_cursor: null,
        },
      ],
    ]);

    await expect(
      client.listCatalog('org_1', 'service', signal)
    ).rejects.toThrow();
  });
});

describe('useLogFacets', () => {
  it('reads nothing while no org is open', () => {
    const client = makeCatalogClient();

    const { result } = renderFacets(client, null);

    expect(result.current).toEqual({
      services: { status: 'no-org' },
      environments: { status: 'no-org' },
    });
    expect(client.listCatalog).not.toHaveBeenCalled();
  });

  it('loads each facet, then offers its values', async () => {
    const client = makeCatalogClient({
      listCatalog: vi.fn<CatalogClient['listCatalog']>((_orgId, kind) =>
        Promise.resolve(
          kind === 'service'
            ? makeCatalogPage(kind, ['api', 'checkout'], 'c2')
            : makeCatalogPage(kind, ['production'])
        )
      ),
    });

    const { result } = renderFacets(client, 'org_1');

    expect(result.current.services).toEqual({ status: 'loading' });
    await waitFor(() => {
      expect(result.current).toEqual({
        services: { status: 'ready', values: ['api', 'checkout'], more: true },
        environments: { status: 'ready', values: ['production'], more: false },
      });
    });
  });

  it('reports one facet’s failure without losing the other', async () => {
    const client = makeCatalogClient({
      listCatalog: vi.fn<CatalogClient['listCatalog']>((_orgId, kind) =>
        kind === 'service'
          ? Promise.reject(new ApiError(503, 'The catalog is unavailable.'))
          : Promise.resolve(makeCatalogPage(kind, ['production']))
      ),
    });

    const { result } = renderFacets(client, 'org_1');

    await waitFor(() => {
      expect(result.current).toEqual({
        services: { status: 'error', message: 'The catalog is unavailable.' },
        environments: { status: 'ready', values: ['production'], more: false },
      });
    });
  });
});
