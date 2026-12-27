/**
 * The console's client for the Spanwake query API: start a query, wait for it
 * and page its results.
 *
 * @packageDocumentation
 */

import { decode, type Decoder } from './decode';
import {
  errorDetail,
  histogramBucketDecoder,
  logEntryDecoder,
  queryAcceptedDecoder,
  queryStatusDecoder,
  resultsPageDecoder,
  spanEntryDecoder,
  type HistogramBucket,
  type LogEntry,
  type QueryAccepted,
  type QueryStatus,
  type ResultsPage,
  type Severity,
  type SpanEntry,
} from './schemas';

/** A half-open time range, as ISO-8601 instants with a timezone. */
export interface TimeRangeBody {
  /** The inclusive start. */
  readonly start: string;
  /** The exclusive end. */
  readonly end: string;
}

/** The conditions a log record must meet, as the API takes them. */
export interface LogFilterBody {
  /** Service names to keep. */
  readonly services: readonly string[];
  /** Environments to keep. */
  readonly environments: readonly string[];
  /** Severity bands to keep. */
  readonly severities: readonly Severity[];
  /** Free text the body must contain, or null. */
  readonly text: string | null;
}

/** A log search request body. */
export interface LogSearchBody {
  /** The event time range to search. */
  readonly time_range: TimeRangeBody;
  /** The conditions a record must meet. */
  readonly filter: LogFilterBody;
  /** The most records to return across every page. */
  readonly limit: number;
}

/** The histogram bucket widths the API accepts. */
export type BucketWidth = '1m' | '5m' | '15m' | '1h' | '6h' | '1d';

/** A histogram request body. */
export interface HistogramBody {
  /** The event time range to count over. */
  readonly time_range: TimeRangeBody;
  /** The conditions a record must meet. */
  readonly filter: LogFilterBody;
  /** The bucket width. */
  readonly bucket: BucketWidth;
  /** `severity` to count each severity separately within a bucket. */
  readonly group_by?: 'severity';
}

/** A trace lookup request body. */
export interface TraceBody {
  /** The trace to fetch. */
  readonly trace_id: string;
  /** Where to look, or null for the API's default lookback. */
  readonly time_range: TimeRangeBody | null;
}

/** Raised when the API answers with a non-success status. */
export class ApiError extends Error {
  /** The HTTP status. */
  readonly status: number;

  /**
   * Creates the error.
   *
   * @param status - The HTTP status.
   * @param message - The API's detail, or a description of the status.
   */
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

/**
 * Raised instead of sending a request when there is no access token, so a
 * signed-out visitor makes no API calls that can only be refused.
 */
export class NotSignedInError extends Error {
  /** Builds the error. */
  constructor() {
    super('No access token is available.');
    this.name = 'NotSignedInError';
  }
}

/** Raised when a query ends failed or cancelled, or never finishes. */
export class QueryFailedError extends Error {
  /**
   * Creates the error.
   *
   * @param message - Why the query did not succeed.
   */
  constructor(message: string) {
    super(message);
    this.name = 'QueryFailedError';
  }
}

/** Supplies the bearer token for a request, or null when there is none. */
export type AccessTokenSource = () => Promise<string | null>;

/** Waits a number of milliseconds, rejecting if the signal aborts. */
export type Sleep = (ms: number, signal: AbortSignal) => Promise<void>;

/** How a query client is built. */
export interface QueryClientOptions extends ApiConnection {
  /** The waits between status polls; the last repeats. */
  readonly pollIntervalsMs?: readonly number[];
  /** The longest a query may take before the client gives up, in ms. */
  readonly timeoutMs?: number;
  /** The sleep used between polls; injectable for tests. */
  readonly sleep?: Sleep;
}

/** The query API operations the console uses. */
export interface QueryClient {
  /** Starts a log search. */
  readonly startLogSearch: (
    body: LogSearchBody,
    signal: AbortSignal
  ) => Promise<QueryAccepted>;
  /** Starts a log histogram. */
  readonly startHistogram: (
    body: HistogramBody,
    signal: AbortSignal
  ) => Promise<QueryAccepted>;
  /** Starts a trace lookup. */
  readonly startTrace: (
    body: TraceBody,
    signal: AbortSignal
  ) => Promise<QueryAccepted>;
  /** Polls a query until it succeeds; throws if it fails. */
  readonly waitForQuery: (
    queryId: string,
    signal: AbortSignal
  ) => Promise<QueryStatus>;
  /** Reads one page of log search results. */
  readonly readLogPage: (
    queryId: string,
    pageToken: string | null,
    pageSize: number,
    signal: AbortSignal
  ) => Promise<ResultsPage<LogEntry>>;
  /** Reads one page of a trace's spans. */
  readonly readTracePage: (
    queryId: string,
    pageToken: string | null,
    pageSize: number,
    signal: AbortSignal
  ) => Promise<ResultsPage<SpanEntry>>;
  /** Reads one page of histogram buckets. */
  readonly readHistogramPage: (
    queryId: string,
    pageToken: string | null,
    pageSize: number,
    signal: AbortSignal
  ) => Promise<ResultsPage<HistogramBucket>>;
}

const DEFAULT_POLL_INTERVALS_MS: readonly number[] = [250, 500, 1000, 2000];
const DEFAULT_TIMEOUT_MS = 120_000;

/**
 * Gives the reason a signal aborted as an Error.
 *
 * @param signal - The aborted signal.
 * @returns Its reason when that is an Error, otherwise an AbortError.
 */
function abortReason(signal: AbortSignal): Error {
  const reason: unknown = signal.reason;
  return reason instanceof Error
    ? reason
    : new DOMException('The operation was aborted.', 'AbortError');
}

/**
 * Waits on a timer, rejecting with the signal's reason if it aborts.
 *
 * @param ms - How long to wait.
 * @param signal - Cancels the wait.
 * @returns A promise that settles after the wait.
 */
export const timerSleep: Sleep = (ms, signal) =>
  new Promise<void>((resolve, reject) => {
    if (signal.aborted) {
      reject(abortReason(signal));
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    /** Clears the timer and rejects when the signal aborts. */
    function onAbort(): void {
      clearTimeout(timer);
      reject(abortReason(signal));
    }
    signal.addEventListener('abort', onAbort, { once: true });
  });

/**
 * Reads a response body as JSON, or null when it is empty or not JSON.
 *
 * @param response - The response to read.
 * @returns The parsed body, or null.
 */
async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (text === '') {
    return null;
  }
  try {
    const parsed: unknown = JSON.parse(text);
    return parsed;
  } catch {
    return null;
  }
}

/** How the console reaches the Spanwake API. */
export interface ApiConnection {
  /** The API origin, without a trailing slash. */
  readonly baseUrl: string;
  /** The bearer token source the console's auth supplies. */
  readonly getAccessToken: AccessTokenSource;
  /** The fetch implementation; defaults to the global one. */
  readonly fetch?: typeof fetch;
}

/** One API call: its method, JSON body and cancellation signal. */
export interface ApiRequestInit {
  /** The HTTP method. */
  readonly method: 'GET' | 'POST' | 'DELETE';
  /** The JSON body, if any. */
  readonly body?: unknown;
  /** Cancels the call. */
  readonly signal: AbortSignal;
}

/**
 * Sends one authenticated API call and decodes its success body.
 *
 * @template T - The decoded body type.
 */
export type ApiRequester = <T>(
  path: string,
  init: ApiRequestInit,
  decoder: Decoder<T>
) => Promise<T>;

/**
 * Builds the authenticated request function every API client shares.
 *
 * @param connection - Where the API is and how to authenticate to it.
 * @returns The request function. It throws NotSignedInError without sending
 *   anything when there is no token, and ApiError on a non-success status.
 */
export function createApiRequester(connection: ApiConnection): ApiRequester {
  const fetchImpl = connection.fetch ?? globalThis.fetch.bind(globalThis);
  const baseUrl = connection.baseUrl.replace(/\/+$/, '');
  return async <T>(
    path: string,
    init: ApiRequestInit,
    decoder: Decoder<T>
  ): Promise<T> => {
    const headers = new Headers({ Accept: 'application/json' });
    const token = await connection.getAccessToken();
    if (token === null) {
      throw new NotSignedInError();
    }
    headers.set('Authorization', `Bearer ${token}`);
    const requestInit: RequestInit = {
      method: init.method,
      headers,
      signal: init.signal,
    };
    if (init.body !== undefined) {
      headers.set('Content-Type', 'application/json');
      requestInit.body = JSON.stringify(init.body);
    }
    const response = await fetchImpl(`${baseUrl}${path}`, requestInit);
    const body = await readJson(response);
    if (!response.ok) {
      throw new ApiError(
        response.status,
        errorDetail(body) ?? `The API answered ${response.status}.`
      );
    }
    return decode(decoder, body);
  };
}

/**
 * Builds a query client over the API at `options.baseUrl`.
 *
 * @param options - Where the API is and how to authenticate to it.
 * @returns The client.
 */
export function createQueryClient(options: QueryClientOptions): QueryClient {
  const intervals = options.pollIntervalsMs ?? DEFAULT_POLL_INTERVALS_MS;
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const sleep = options.sleep ?? timerSleep;
  const request = createApiRequester(options);

  /**
   * Builds the results path for one page.
   *
   * @param queryId - The query id.
   * @param pageToken - The page token, or null for the first page.
   * @param pageSize - The page size.
   * @returns The path with its query string.
   */
  function resultsPath(
    queryId: string,
    pageToken: string | null,
    pageSize: number
  ): string {
    const params = new URLSearchParams({ page_size: String(pageSize) });
    if (pageToken !== null) {
      params.set('page_token', pageToken);
    }
    return `/v1/query/${encodeURIComponent(queryId)}/results?${params.toString()}`;
  }

  return {
    startLogSearch: (body, signal) =>
      request(
        '/v1/query/logs',
        { method: 'POST', body, signal },
        queryAcceptedDecoder
      ),
    startHistogram: (body, signal) =>
      request(
        '/v1/query/histograms',
        { method: 'POST', body, signal },
        queryAcceptedDecoder
      ),
    startTrace: (body, signal) =>
      request(
        '/v1/query/traces',
        { method: 'POST', body, signal },
        queryAcceptedDecoder
      ),
    async waitForQuery(queryId, signal) {
      const deadline = Date.now() + timeoutMs;
      for (let attempt = 0; ; attempt += 1) {
        const status = await request(
          `/v1/query/${encodeURIComponent(queryId)}`,
          { method: 'GET', signal },
          queryStatusDecoder
        );
        if (status.state === 'succeeded') {
          return status;
        }
        if (status.state === 'failed' || status.state === 'cancelled') {
          throw new QueryFailedError(
            status.error ?? `The query was ${status.state}.`
          );
        }
        if (Date.now() >= deadline) {
          throw new QueryFailedError('The query took too long to finish.');
        }
        const wait = intervals[Math.min(attempt, intervals.length - 1)] ?? 1000;
        await sleep(wait, signal);
      }
    },
    readLogPage: (queryId, pageToken, pageSize, signal) =>
      request(
        resultsPath(queryId, pageToken, pageSize),
        { method: 'GET', signal },
        resultsPageDecoder('log_search', logEntryDecoder)
      ),
    readTracePage: (queryId, pageToken, pageSize, signal) =>
      request(
        resultsPath(queryId, pageToken, pageSize),
        { method: 'GET', signal },
        resultsPageDecoder('trace', spanEntryDecoder)
      ),
    readHistogramPage: (queryId, pageToken, pageSize, signal) =>
      request(
        resultsPath(queryId, pageToken, pageSize),
        { method: 'GET', signal },
        resultsPageDecoder('histogram', histogramBucketDecoder)
      ),
  };
}

/**
 * Reads every page of a query's results.
 *
 * @param readPage - Reads one page from a token.
 * @param signal - Cancels the reads.
 * @returns Every item, in the API's order.
 */
export async function readAllPages<T>(
  readPage: (
    pageToken: string | null,
    signal: AbortSignal
  ) => Promise<ResultsPage<T>>,
  signal: AbortSignal
): Promise<readonly T[]> {
  const items: T[] = [];
  let token: string | null = null;
  do {
    const page: ResultsPage<T> = await readPage(token, signal);
    items.push(...page.items);
    token = page.nextPageToken;
  } while (token !== null);
  return items;
}

/**
 * Describes an error for a person reading the console.
 *
 * @param error - What was thrown.
 * @returns A sentence to show.
 */
export function describeError(error: unknown): string {
  if (
    error instanceof NotSignedInError ||
    (error instanceof ApiError && error.status === 401)
  ) {
    return 'You are not signed in to an organisation that can run this query.';
  }
  if (error instanceof Error) {
    return error.message;
  }
  return 'Something went wrong running the query.';
}
