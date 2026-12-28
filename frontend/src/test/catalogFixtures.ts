/**
 * Fake catalog values and a stubbed catalog client for tests.
 *
 * @packageDocumentation
 */

import { vi } from 'vitest';
import type { CatalogClient, CatalogEntry, CatalogKind } from '../logs/catalog';
import type { CursorPage } from '../projects/schemas';

/**
 * Builds one page of catalog entries.
 *
 * @param kind - What the values name.
 * @param values - The values.
 * @param nextCursor - The cursor for the next page, or null at the end.
 * @returns The page.
 */
export function makeCatalogPage(
  kind: CatalogKind,
  values: readonly string[],
  nextCursor: string | null = null
): CursorPage<CatalogEntry> {
  return {
    items: values.map((value) => ({
      kind,
      value,
      service: null,
      lastSeen: '2026-12-26T12:00:00Z',
    })),
    nextCursor,
  };
}

/**
 * Builds a catalog client whose calls are mocks, rejecting unless stubbed.
 *
 * @param overrides - The methods the test stubs.
 * @returns The client.
 */
export function makeCatalogClient(
  overrides: Partial<CatalogClient> = {}
): CatalogClient {
  return {
    listCatalog: vi.fn(() =>
      Promise.reject(new Error('This call is not stubbed.'))
    ),
    listOperations: vi.fn(() =>
      Promise.reject(new Error('This call is not stubbed.'))
    ),
    ...overrides,
  };
}
