/**
 * Trace search filter state: how it reads from and writes to the URL, and how
 * it becomes a query API request.
 *
 * @packageDocumentation
 */

import {
  TRACE_SORTS,
  type TimeRangeBody,
  type TraceSearchBody,
  type TraceSort,
} from '../api/client';
import {
  MAX_FILTER_VALUES,
  RANGE_PRESETS,
  splitList,
  toInstant,
  toRange,
  type RangePreset,
  type SearchSuggestion,
} from '../logs/filters';

/** The traces a search returns across every page, the API's own maximum. */
export const TRACE_SEARCH_LIMIT = 1000;

/** Nanoseconds in one millisecond. */
const NANOS_PER_MS = 1e6;

/** The longest duration filter whose nanoseconds stay exact, in ms. */
export const MAX_DURATION_MS = Math.floor(
  Number.MAX_SAFE_INTEGER / NANOS_PER_MS
);

/** A trace search, as the URL and the filter form hold it. */
export interface TraceSearchState {
  /** Root span services to keep; empty keeps every service. */
  readonly services: readonly string[];
  /** Root span environments to keep; empty keeps every environment. */
  readonly environments: readonly string[];
  /** Root span names to keep; empty keeps every operation. */
  readonly operations: readonly string[];
  /** The shortest root span to keep, in ms, or null. */
  readonly minDurationMs: number | null;
  /** The longest root span to keep, in ms, or null. */
  readonly maxDurationMs: number | null;
  /** Whether to keep only traces with an error span. */
  readonly errorsOnly: boolean;
  /** The order traces are listed in. */
  readonly sort: TraceSort;
  /** How far back from `until` to search. */
  readonly range: RangePreset;
  /** The range's end as an ISO instant, or null for now. */
  readonly until: string | null;
}

/** The trace search shown when the URL names no filters. */
export const DEFAULT_TRACE_SEARCH: TraceSearchState = {
  services: [],
  environments: [],
  operations: [],
  minDurationMs: null,
  maxDurationMs: null,
  errorsOnly: false,
  sort: 'newest',
  range: '1h',
  until: null,
};

/**
 * Reads a duration bound, refusing anything that is not a usable length.
 *
 * @param value - The candidate in milliseconds, or null.
 * @returns The bound, or null.
 */
export function toDurationMs(value: string | null): number | null {
  if (value === null || value.trim() === '') {
    return null;
  }
  const ms = Number(value);
  return ms >= 0 && ms <= MAX_DURATION_MS ? ms : null;
}

/**
 * Tells whether two duration bounds can match nothing.
 *
 * @param minMs - The shortest duration, or null.
 * @param maxMs - The longest duration, or null.
 * @returns Whether the shortest is above the longest.
 */
export function durationsInverted(
  minMs: number | null,
  maxMs: number | null
): boolean {
  return minMs !== null && maxMs !== null && minMs > maxMs;
}

/**
 * Reads a trace search from URL parameters, ignoring anything invalid.
 *
 * @param params - The URL's search parameters.
 * @returns The search they describe.
 */
export function parseTraceSearch(params: URLSearchParams): TraceSearchState {
  const minMs = toDurationMs(params.get('min'));
  const maxMs = toDurationMs(params.get('max'));
  const inverted = durationsInverted(minMs, maxMs);
  const operations = params.getAll('op').filter((value) => value !== '');
  return {
    services: splitList(params.get('service')),
    environments: splitList(params.get('env')),
    operations: [...new Set(operations)].slice(0, MAX_FILTER_VALUES),
    minDurationMs: inverted ? null : minMs,
    maxDurationMs: inverted ? null : maxMs,
    errorsOnly: params.get('errors') === '1',
    sort:
      TRACE_SORTS.find((sort) => sort === params.get('sort')) ??
      DEFAULT_TRACE_SEARCH.sort,
    range: toRange(params.get('range')),
    until: toInstant(params.get('until')),
  };
}

/**
 * Writes a trace search to URL parameters, leaving defaults out. Operations
 * repeat their parameter, because a span name may hold a comma.
 *
 * @param state - The search.
 * @param params - The parameters to write into; others are kept.
 */
export function writeTraceSearch(
  state: TraceSearchState,
  params: URLSearchParams
): void {
  const entries: readonly (readonly [string, readonly string[]])[] = [
    ['service', state.services.length > 0 ? [state.services.join(',')] : []],
    [
      'env',
      state.environments.length > 0 ? [state.environments.join(',')] : [],
    ],
    ['op', state.operations],
    ['min', state.minDurationMs === null ? [] : [String(state.minDurationMs)]],
    ['max', state.maxDurationMs === null ? [] : [String(state.maxDurationMs)]],
    ['errors', state.errorsOnly ? ['1'] : []],
    ['sort', state.sort === DEFAULT_TRACE_SEARCH.sort ? [] : [state.sort]],
    ['range', state.range === DEFAULT_TRACE_SEARCH.range ? [] : [state.range]],
    ['until', state.until === null ? [] : [state.until]],
  ];
  for (const [key, values] of entries) {
    params.delete(key);
    for (const value of values) {
      params.append(key, value);
    }
  }
}

/**
 * Converts a duration bound to the API's unit.
 *
 * @param ms - The bound in milliseconds, or null.
 * @returns The bound in whole nanoseconds, or null.
 */
function toNanos(ms: number | null): number | null {
  return ms === null ? null : Math.round(ms * NANOS_PER_MS);
}

/**
 * Builds the trace search request for a search.
 *
 * @param state - The search.
 * @param range - The resolved time range.
 * @returns The request body.
 */
export function toTraceSearchBody(
  state: TraceSearchState,
  range: TimeRangeBody
): TraceSearchBody {
  return {
    time_range: range,
    filter: {
      services: state.services,
      environments: state.environments,
      operations: state.operations,
      min_duration_ns: toNanos(state.minDurationMs),
      max_duration_ns: toNanos(state.maxDurationMs),
      error: state.errorsOnly ? true : null,
    },
    sort: state.sort,
    limit: TRACE_SEARCH_LIMIT,
  };
}

/**
 * Counts the filters a search uses, leaving out its range and order.
 *
 * @param state - The search.
 * @returns The number of filters in use.
 */
export function countTraceFilters(
  state: Omit<TraceSearchState, 'sort' | 'range' | 'until'>
): number {
  return (
    state.services.length +
    state.environments.length +
    state.operations.length +
    (state.minDurationMs === null ? 0 : 1) +
    (state.maxDurationMs === null ? 0 : 1) +
    (state.errorsOnly ? 1 : 0)
  );
}

/**
 * Picks the next step for a search that matched nothing: drop its filters if
 * it has any, otherwise look further back.
 *
 * @param state - The search that matched nothing.
 * @returns The broader search, or null when it is already the widest.
 */
export function widenTraceSearch(
  state: TraceSearchState
): SearchSuggestion<TraceSearchState> | null {
  const { sort, range, until } = state;
  if (countTraceFilters(state) > 0) {
    return {
      label: 'Clear filters',
      search: { ...DEFAULT_TRACE_SEARCH, sort, range, until },
    };
  }
  const wider = RANGE_PRESETS[RANGE_PRESETS.indexOf(range) + 1];
  return wider === undefined
    ? null
    : {
        label: `Search the last ${wider}`,
        search: { ...state, range: wider, until: null },
      };
}
