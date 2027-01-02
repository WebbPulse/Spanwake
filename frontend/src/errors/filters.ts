/**
 * Error list filter state, and how it reads from and writes to the URL.
 *
 * @packageDocumentation
 */

import { ERROR_STATES, type ErrorState } from './schemas';

/** The orders the error list offers, each descending. */
export const ERROR_SORTS = ['last_seen', 'event_count'] as const;

/** One of {@link ERROR_SORTS}. */
export type ErrorSort = (typeof ERROR_SORTS)[number];

/** The URL's word for groups in every state. */
const ANY_STATE = 'all';

/** An error list search, as the URL and the filter form hold it. */
export interface ErrorSearchState {
  /** The state to keep, or null for every state. */
  readonly state: ErrorState | null;
  /** The service to keep, or null for every service. */
  readonly service: string | null;
  /** The environment to keep, or null for every environment. */
  readonly environment: string | null;
  /** What to order by. */
  readonly sort: ErrorSort;
}

/** The search shown when the URL names none. */
export const DEFAULT_ERROR_SEARCH: ErrorSearchState = {
  state: 'unresolved',
  service: null,
  environment: null,
  sort: 'last_seen',
};

/**
 * Reads the state filter, falling back to unresolved groups.
 *
 * @param value - The URL's value, or null.
 * @returns The state to keep, or null for every state.
 */
function toStateFilter(value: string | null): ErrorState | null {
  if (value === ANY_STATE) {
    return null;
  }
  return (
    ERROR_STATES.find((state) => state === value) ?? DEFAULT_ERROR_SEARCH.state
  );
}

/**
 * Narrows a string to a sort, falling back to the default.
 *
 * @param value - The candidate, or null.
 * @returns The sort.
 */
export function toErrorSort(value: string | null): ErrorSort {
  return (
    ERROR_SORTS.find((sort) => sort === value) ?? DEFAULT_ERROR_SEARCH.sort
  );
}

/**
 * Reads a filter value, treating a blank one as unset.
 *
 * @param value - The URL's value, or null.
 * @returns The trimmed value, or null.
 */
function toValue(value: string | null): string | null {
  const trimmed = (value ?? '').trim();
  return trimmed === '' ? null : trimmed;
}

/**
 * Reads an error search from URL parameters, ignoring anything invalid.
 *
 * @param params - The URL's search parameters.
 * @returns The search they describe.
 */
export function parseErrorSearch(params: URLSearchParams): ErrorSearchState {
  return {
    state: toStateFilter(params.get('status')),
    service: toValue(params.get('service')),
    environment: toValue(params.get('env')),
    sort: toErrorSort(params.get('sort')),
  };
}

/**
 * Writes an error search to URL parameters, leaving defaults out.
 *
 * @param search - The search.
 * @param params - The parameters to write into; others are kept.
 */
export function writeErrorSearch(
  search: ErrorSearchState,
  params: URLSearchParams
): void {
  if (search.state !== DEFAULT_ERROR_SEARCH.state) {
    params.set('status', search.state ?? ANY_STATE);
  }
  if (search.service !== null) {
    params.set('service', search.service);
  }
  if (search.environment !== null) {
    params.set('env', search.environment);
  }
  if (search.sort !== DEFAULT_ERROR_SEARCH.sort) {
    params.set('sort', search.sort);
  }
}

/**
 * Counts the filters that differ from the default search, order aside.
 *
 * @param search - The search.
 * @returns How many filters are in use.
 */
export function countErrorFilters(search: ErrorSearchState): number {
  return [
    search.state !== DEFAULT_ERROR_SEARCH.state,
    search.service !== null,
    search.environment !== null,
  ].filter(Boolean).length;
}
