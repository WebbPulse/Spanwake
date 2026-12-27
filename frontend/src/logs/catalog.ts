/**
 * Reads the services and environments an org's telemetry carried from the
 * catalog route, `GET /v1/orgs/{org_id}/catalog`, to fill the log search
 * pickers.
 *
 * @packageDocumentation
 */

import { createContext, useContext, useMemo } from 'react';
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
}

/**
 * Builds a catalog client over a shared API requester.
 *
 * @param request - The authenticated request function.
 * @returns The client.
 */
export function createCatalogClient(request: ApiRequester): CatalogClient {
  return {
    listCatalog: (orgId, kind, signal) =>
      request(
        `/v1/orgs/${encodeURIComponent(orgId)}/catalog?${new URLSearchParams({
          kind,
          limit: String(CATALOG_PAGE_LIMIT),
          include_total: 'false',
        }).toString()}`,
        { method: 'GET', signal },
        cursorPageDecoder(catalogEntryDecoder)
      ),
  };
}

/** Carries the catalog client to the log search. */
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
 * Reads one facet's values for an org, and reports where that read is.
 *
 * @param client - The catalog client.
 * @param orgId - The org, or null when none is open.
 * @param kind - The facet's catalog kind.
 * @returns The facet's options.
 */
function useFacet(
  client: CatalogClient,
  orgId: string | null,
  kind: CatalogKind
): FacetOptions {
  const task = useMemo<AsyncTask<Listed> | null>(
    () =>
      orgId === null
        ? null
        : async (signal) => {
            const page = await client.listCatalog(orgId, kind, signal);
            return {
              values: page.items.map((entry) => entry.value),
              more: page.nextCursor !== null,
            };
          },
    [client, orgId, kind]
  );
  const state = useAsyncResult(task);
  switch (state.status) {
    case 'idle':
      return { status: 'no-org' };
    case 'loading':
      return { status: 'loading' };
    case 'error':
      return { status: 'error', message: state.message };
    case 'ready':
      return { status: 'ready', ...state.value };
  }
}

/**
 * Reads the services and environments an org's telemetry carried.
 *
 * @param orgId - The org whose catalog to read, or null when none is open.
 * @returns Each facet's options, loading until its read settles.
 */
export function useLogFacets(orgId: string | null): LogFacets {
  const client = useCatalogClient();
  return {
    services: useFacet(client, orgId, 'service'),
    environments: useFacet(client, orgId, 'environment'),
  };
}
