/**
 * Reads the services and environments an org's telemetry carried from the
 * catalog route, `GET /v1/orgs/{org_id}/catalog`, to fill the search pickers.
 *
 * @packageDocumentation
 */

import { createContext, useCallback, useContext, useMemo } from 'react';
import type { ApiRequester } from '../api/client';
import { nullable, object, oneOf, string, type Decoder } from '../api/decode';
import { useAsyncResult, type AsyncTask } from '../api/hooks';
import { cursorPageDecoder, type CursorPage } from '../projects/schemas';
import type { FacetOptions, LogFacets } from './facets';

/** The kinds of value the catalog lists. */
export const CATALOG_KINDS = ['service', 'environment', 'operation'] as const;

/** One kind of value the catalog lists. */
export type CatalogKind = (typeof CATALOG_KINDS)[number];

/** The most values one catalog page returns, the route's own maximum. */
export const CATALOG_PAGE_LIMIT = 500;

/** One distinct value an org's telemetry carried. */
export interface CatalogEntry {
  /** What the value names. */
  readonly kind: CatalogKind;
  /** The value. */
  readonly value: string;
  /** The service an operation belongs to, null for other kinds. */
  readonly service: string | null;
  /** When ingest last recorded it, as an ISO instant accurate to the hour. */
  readonly lastSeen: string;
}

/** Decodes one catalog entry. */
export const catalogEntryDecoder: Decoder<CatalogEntry> = object((field) => ({
  kind: field('kind', oneOf(CATALOG_KINDS)),
  value: field('value', string),
  service: field('service', nullable(string)),
  lastSeen: field('last_seen', string),
}));

/** Reads the catalog. */
export interface CatalogClient {
  /** Lists the first page of one kind of value an org's telemetry carried. */
  readonly listCatalog: (
    orgId: string,
    kind: CatalogKind,
    signal: AbortSignal
  ) => Promise<CursorPage<CatalogEntry>>;
  /** Lists the first page of operations, of one service or of the whole org. */
  readonly listOperations: (
    orgId: string,
    service: string | null,
    signal: AbortSignal
  ) => Promise<CursorPage<CatalogEntry>>;
}

/**
 * Builds a catalog client over a shared API requester.
 *
 * @param request - The authenticated request function.
 * @returns The client.
 */
export function createCatalogClient(request: ApiRequester): CatalogClient {
  /**
   * Reads the first page of one kind of value.
   *
   * @param orgId - The org.
   * @param kind - What to list.
   * @param service - The service to narrow operations to, or null.
   * @param signal - Cancels the read.
   * @returns The page.
   */
  function read(
    orgId: string,
    kind: CatalogKind,
    service: string | null,
    signal: AbortSignal
  ): Promise<CursorPage<CatalogEntry>> {
    const params = new URLSearchParams({
      kind,
      limit: String(CATALOG_PAGE_LIMIT),
      include_total: 'false',
    });
    if (service !== null) {
      params.set('service', service);
    }
    return request(
      `/v1/orgs/${encodeURIComponent(orgId)}/catalog?${params.toString()}`,
      { method: 'GET', signal },
      cursorPageDecoder(catalogEntryDecoder)
    );
  }

  return {
    listCatalog: (orgId, kind, signal) => read(orgId, kind, null, signal),
    listOperations: (orgId, service, signal) =>
      read(orgId, 'operation', service, signal),
  };
}

/** Carries the catalog client to the searches. */
export const CatalogClientContext = createContext<CatalogClient | null>(null);

/**
 * Reads the catalog client from context.
 *
 * @returns The client.
 * @throws Error when no provider is mounted.
 */
export function useCatalogClient(): CatalogClient {
  const client = useContext(CatalogClientContext);
  if (client === null) {
    throw new Error('CatalogClientContext is not provided.');
  }
  return client;
}

/** A catalog page's values, as the pickers offer them. */
interface Listed {
  /** The values. */
  readonly values: readonly string[];
  /** Whether the catalog holds more than were read. */
  readonly more: boolean;
}

/**
 * Reads one facet's distinct values, and reports where that read is.
 *
 * @param read - Reads the catalog page. Memoize it so it changes only when its
 *   inputs do.
 * @returns The facet's options.
 */
function useFacetPage(read: AsyncTask<CursorPage<CatalogEntry>>): FacetOptions {
  const task = useMemo<AsyncTask<Listed>>(
    () => async (signal) => {
      const page = await read(signal);
      return {
        values: [...new Set(page.items.map((entry) => entry.value))],
        more: page.nextCursor !== null,
      };
    },
    [read]
  );
  const state = useAsyncResult(task);
  switch (state.status) {
    case 'idle':
    case 'loading':
      return { status: 'loading' };
    case 'error':
      return { status: 'error', message: state.message };
    case 'ready':
      return { status: 'ready', ...state.value };
  }
}

/**
 * Reads one kind of value an org's telemetry carried.
 *
 * @param client - The catalog client.
 * @param orgId - The org.
 * @param kind - The facet's catalog kind.
 * @returns The facet's options.
 */
function useFacet(
  client: CatalogClient,
  orgId: string,
  kind: CatalogKind
): FacetOptions {
  return useFacetPage(
    useCallback(
      (signal) => client.listCatalog(orgId, kind, signal),
      [client, orgId, kind]
    )
  );
}

/**
 * Reads the operations an org's telemetry carried. An operation several
 * services share is offered once.
 *
 * @param orgId - The org whose catalog to read.
 * @param service - The service to narrow to, or null for every service.
 * @returns The operations, loading until the read settles.
 */
export function useOperationFacet(
  orgId: string,
  service: string | null
): FacetOptions {
  const client = useCatalogClient();
  return useFacetPage(
    useCallback(
      (signal) => client.listOperations(orgId, service, signal),
      [client, orgId, service]
    )
  );
}

/**
 * Reads the services and environments an org's telemetry carried.
 *
 * @param orgId - The org whose catalog to read.
 * @returns Each facet's options, loading until its read settles.
 */
export function useLogFacets(orgId: string): LogFacets {
  const client = useCatalogClient();
  return {
    services: useFacet(client, orgId, 'service'),
    environments: useFacet(client, orgId, 'environment'),
  };
}
