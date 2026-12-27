/**
 * Log search filter state: how it reads from and writes to the URL, and how
 * it becomes a query API request.
 *
 * @packageDocumentation
 */

import type {
  BucketWidth,
  HistogramBody,
  LogFilterBody,
  LogSearchBody,
  TimeRangeBody,
} from '../api/client';
import { SEVERITIES, type Severity } from '../api/schemas';
import { BUCKET_MS } from './volume';

/** The relative time ranges the search offers. */
export const RANGE_PRESETS = ['15m', '1h', '6h', '24h', '7d'] as const;

/** One relative time range. */
export type RangePreset = (typeof RANGE_PRESETS)[number];

/** Each preset's length in milliseconds. */
export const RANGE_MS: Readonly<Record<RangePreset, number>> = {
  '15m': 15 * 60_000,
  '1h': 60 * 60_000,
  '6h': 6 * 60 * 60_000,
  '24h': 24 * 60 * 60_000,
  '7d': 7 * 24 * 60 * 60_000,
};

/** The histogram bucket each preset uses, keeping bars between 15 and 168. */
export const RANGE_BUCKET: Readonly<Record<RangePreset, BucketWidth>> = {
  '15m': '1m',
  '1h': '1m',
  '6h': '15m',
  '24h': '1h',
  '7d': '6h',
};

/** The bucket widths a custom range may use, narrowest first. */
const BUCKET_WIDTHS: readonly BucketWidth[] = [
  '1m',
  '5m',
  '15m',
  '1h',
  '6h',
  '1d',
];

/** The most bars a custom range is drawn with. */
const MAX_CUSTOM_BARS = 120;

/** The rows a log search returns across every page. */
export const SEARCH_LIMIT = 1000;

/** The most values the API accepts in one filter list. */
export const MAX_FILTER_VALUES = 20;

/** A log search, as the URL and the filter form hold it. */
export interface LogSearchState {
  /** Free text the body must contain, or empty. */
  readonly text: string;
  /** Severity bands to keep; empty keeps every band. */
  readonly severities: readonly Severity[];
  /** Services to keep; empty keeps every service. */
  readonly services: readonly string[];
  /** Environments to keep; empty keeps every environment. */
  readonly environments: readonly string[];
  /** How far back from `until` to search, unless `since` is set. */
  readonly range: RangePreset;
  /** A custom range's start as an ISO instant, or null to use `range`. */
  readonly since: string | null;
  /** The range's end as an ISO instant, or null for now. */
  readonly until: string | null;
  /** The org whose catalog fills the service and environment pickers. */
  readonly orgId: string | null;
}

/** The search shown when the URL names none. */
export const DEFAULT_LOG_SEARCH: LogSearchState = {
  text: '',
  severities: [],
  services: [],
  environments: [],
  range: '1h',
  since: null,
  until: null,
  orgId: null,
};

/** What an org id may look like. */
const ORG_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/**
 * Splits a comma-separated list, dropping blanks and duplicates.
 *
 * @param value - The raw list, or null.
 * @returns The distinct trimmed values, capped at the API's limit.
 */
export function splitList(value: string | null): readonly string[] {
  if (value === null) {
    return [];
  }
  const values = value
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry !== '');
  return [...new Set(values)].slice(0, MAX_FILTER_VALUES);
}

/**
 * Narrows a string to a severity band.
 *
 * @param value - The candidate.
 * @returns The band, or undefined when it is not one.
 */
function toSeverity(value: string): Severity | undefined {
  const upper = value.toUpperCase();
  return SEVERITIES.find((severity) => severity === upper);
}

/**
 * Narrows a string to a range preset.
 *
 * @param value - The candidate, or null.
 * @returns The preset, or the default when it is not one.
 */
function toRange(value: string | null): RangePreset {
  return (
    RANGE_PRESETS.find((preset) => preset === value) ?? DEFAULT_LOG_SEARCH.range
  );
}

/**
 * Reads a valid ISO instant, refusing anything `Date` cannot parse.
 *
 * @param value - The candidate, or null.
 * @returns The normalised instant, or null.
 */
function toInstant(value: string | null): string | null {
  if (value === null || value === '') {
    return null;
  }
  const time = Date.parse(value);
  return Number.isNaN(time) ? null : new Date(time).toISOString();
}

/**
 * Reads an org id, dropping a malformed one.
 *
 * @param value - The raw parameter.
 * @returns The org id, or null.
 */
function toOrgId(value: string | null): string | null {
  return value !== null && ORG_ID_PATTERN.test(value) ? value : null;
}

/**
 * Keeps a custom range's start only when it comes before a set end.
 *
 * @param since - The candidate start, or null.
 * @param until - The end, or null for now.
 * @returns The start, or null when the range is not a valid custom range.
 */
function customStart(
  since: string | null,
  until: string | null
): string | null {
  if (since === null || until === null) {
    return null;
  }
  return Date.parse(since) < Date.parse(until) ? since : null;
}

/**
 * Reads a log search from URL parameters, ignoring anything invalid.
 *
 * @param params - The URL's search parameters.
 * @returns The search they describe.
 */
export function parseLogSearch(params: URLSearchParams): LogSearchState {
  const severities = splitList(params.get('severity')).flatMap((value) => {
    const severity = toSeverity(value);
    return severity === undefined ? [] : [severity];
  });
  return {
    text: (params.get('q') ?? '').trim(),
    severities,
    services: splitList(params.get('service')),
    environments: splitList(params.get('env')),
    range: toRange(params.get('range')),
    since: customStart(
      toInstant(params.get('since')),
      toInstant(params.get('until'))
    ),
    until: toInstant(params.get('until')),
    orgId: toOrgId(params.get('org')),
  };
}

/**
 * Writes a log search to URL parameters, leaving defaults out.
 *
 * @param state - The search.
 * @param params - The parameters to write into; others are kept.
 */
export function writeLogSearch(
  state: LogSearchState,
  params: URLSearchParams
): void {
  const entries: readonly (readonly [string, string])[] = [
    ['q', state.text],
    ['severity', state.severities.join(',')],
    ['service', state.services.join(',')],
    ['env', state.environments.join(',')],
    ['range', state.range === DEFAULT_LOG_SEARCH.range ? '' : state.range],
    ['since', state.since ?? ''],
    ['until', state.until ?? ''],
    ['org', state.orgId ?? ''],
  ];
  for (const [key, value] of entries) {
    if (value === '') {
      params.delete(key);
    } else {
      params.set(key, value);
    }
  }
}

/**
 * Resolves a search's time range against a clock.
 *
 * @param state - The search.
 * @param now - The current time, used when the search has no `until`.
 * @returns The absolute range.
 */
export function resolveTimeRange(
  state: LogSearchState,
  now: Date
): TimeRangeBody {
  const end = state.until === null ? now.getTime() : Date.parse(state.until);
  if (state.since !== null && state.until !== null) {
    return { start: state.since, end: new Date(end).toISOString() };
  }
  return {
    start: new Date(end - RANGE_MS[state.range]).toISOString(),
    end: new Date(end).toISOString(),
  };
}

/**
 * Builds the API filter for a search.
 *
 * @param state - The search.
 * @returns The filter body.
 */
export function toLogFilter(state: LogSearchState): LogFilterBody {
  return {
    services: state.services,
    environments: state.environments,
    severities: state.severities,
    text: state.text === '' ? null : state.text.slice(0, 512),
  };
}

/**
 * Builds the log search request for a search.
 *
 * @param state - The search.
 * @param range - The resolved time range.
 * @returns The request body.
 */
export function toLogSearchBody(
  state: LogSearchState,
  range: TimeRangeBody
): LogSearchBody {
  return { time_range: range, filter: toLogFilter(state), limit: SEARCH_LIMIT };
}

/**
 * Builds the histogram request for a search, its bucket picked by the range.
 *
 * @param state - The search.
 * @param range - The resolved time range.
 * @returns The request body.
 */
export function toHistogramBody(
  state: LogSearchState,
  range: TimeRangeBody
): HistogramBody {
  return {
    time_range: range,
    filter: toLogFilter(state),
    bucket: histogramBucket(state, range),
    group_by: 'severity',
  };
}

/**
 * Picks the histogram bucket for a search: the preset's own, or for a custom
 * range the narrowest width that keeps the bars at a readable count.
 *
 * @param state - The search.
 * @param range - The resolved time range.
 * @returns The bucket width.
 */
export function histogramBucket(
  state: LogSearchState,
  range: TimeRangeBody
): BucketWidth {
  if (state.since === null) {
    return RANGE_BUCKET[state.range];
  }
  const spanMs = Date.parse(range.end) - Date.parse(range.start);
  return (
    BUCKET_WIDTHS.find(
      (width) => spanMs / BUCKET_MS[width] <= MAX_CUSTOM_BARS
    ) ?? '1d'
  );
}

/** A broader search to offer when one matches nothing. */
export interface SearchSuggestion {
  /** What the button says. */
  readonly label: string;
  /** The broader search. */
  readonly search: LogSearchState;
}

/**
 * Picks the next step for a search that matched nothing: drop its filters if
 * it has any, otherwise look further back.
 *
 * @param state - The search that matched nothing.
 * @returns The broader search, or null when it is already the widest.
 */
export function widenSearch(state: LogSearchState): SearchSuggestion | null {
  const filtered =
    state.text !== '' ||
    state.severities.length > 0 ||
    state.services.length > 0 ||
    state.environments.length > 0;
  if (filtered) {
    return {
      label: 'Clear filters',
      search: {
        ...state,
        text: '',
        severities: [],
        services: [],
        environments: [],
      },
    };
  }
  const wider =
    state.since === null
      ? RANGE_PRESETS[RANGE_PRESETS.indexOf(state.range) + 1]
      : '7d';
  if (wider === undefined) {
    return null;
  }
  return {
    label: `Search the last ${wider}`,
    search: { ...state, range: wider, since: null, until: null },
  };
}
