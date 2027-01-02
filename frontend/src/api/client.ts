/**
 * The console's client for the Spanwake query API: start a query, wait for it
 * and page its results.
 *
 * @packageDocumentation
 */

import {
  AccountChangedError,
  retryAfterFromHeaders,
} from '@webbpulse/api-client';
import { decode, type Decoder } from './decode';
import {
  errorDetail,
  histogramBucketDecoder,
  logEntryDecoder,
  queryAcceptedDecoder,
  queryStatusDecoder,
  resultsPageDecoder,
  spanEntryDecoder,
  traceSummaryDecoder,
  type HistogramBucket,
  type LogEntry,
  type QueryAccepted,
  type QueryStatus,
  type ResultsPage,
  type Severity,
  type SpanEntry,
  type TraceSummary,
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

/** The orders a trace search lists its traces in. */
export const TRACE_SORTS = ['newest', 'slowest'] as const;

/** One trace search order. */
export type TraceSort = (typeof TRACE_SORTS)[number];

/** The conditions a trace must meet, as the API takes them. */
export interface TraceFilterBody {
  /** Root span services to keep. */
  readonly services: readonly string[];
  /** Root span environments to keep. */
  readonly environments: readonly string[];
  /** Root span names to keep. */
  readonly operations: readonly string[];
  /** The shortest root span to keep, in nanoseconds, or null. */
  readonly min_duration_ns: number | null;
  /** The longest root span to keep, in nanoseconds, or null. */
  readonly max_duration_ns: number | null;
  /** True to keep only traces with an error span, or null for every trace. */
  readonly error: true | null;
}

/** A trace search request body. */
export interface TraceSearchBody {
  /** The range the root span must start in. */
  readonly time_range: TimeRangeBody;
  /** The conditions a trace must meet. */
  readonly filter: TraceFilterBody;
  /** The order to list traces in. */
  readonly sort: TraceSort;
  /** The most traces to return across every page. */
  readonly limit: number;
}

/** Raised when the API answers with a non-success status. */
export class ApiError extends Error {
  /** The HTTP status. */
  readonly status: number;
  /** The sentence the API wrote for the caller, or null when it sent none. */
  readonly detail: string | null;
  /** The seconds its `Retry-After` header asked for, or null without one. */
  readonly retryAfterSeconds: number | null;

  /**
   * Creates the error.
   *
   * @param status - The HTTP status.
   * @param detail - The sentence the API wrote for the caller, or null.
   * @param retryAfterSeconds - The wait the API asked for, or null.
   */
  constructor(
    status: number,
    detail: string | null,
    retryAfterSeconds: number | null = null
  ) {
    super(detail ?? `The API answered ${String(status)}.`);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

/** Raised when a request got no complete answer from the API. */
export class NetworkError extends Error {
  /**
   * Creates the error.
   *
   * @param cause - What the browser reported.
   */
  constructor(cause: unknown) {
    super('The API could not be reached.', { cause });
    this.name = 'NetworkError';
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
  /** Whether the query ran out of time. */
  readonly timedOut: boolean;

  /**
   * Creates the error.
   *
   * @param message - Why the query did not succeed, safe to show.
   * @param timedOut - Whether the query ran out of time.
   */
  constructor(message: string, timedOut = false) {
    super(message);
    this.name = 'QueryFailedError';
    this.timedOut = timedOut;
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
  /** Starts a trace search. */
  readonly startTraceSearch: (
    body: TraceSearchBody,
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
  /** Reads one page of trace search results. */
  readonly readTraceSearchPage: (
    queryId: string,
    pageToken: string | null,
    pageSize: number,
    signal: AbortSignal
  ) => Promise<ResultsPage<TraceSummary>>;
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

/** The waits after a 429 that names none; their count is the retry limit. */
const RATE_LIMIT_WAITS_MS: readonly number[] = [1000, 2000];

/** The longest `Retry-After` waited out before the failure is shown. */
const MAX_RATE_LIMIT_WAIT_MS = 5000;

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
  /**
   * Names the account the session belongs to now, or null while none is known.
   * A call made under one account is never sent, repeated or replayed under
   * another.
   */
  readonly getAccountId: () => string | null;
  /**
   * Renews an expired access token, resolving to the new one, or to null when
   * the session is over. Concurrent calls must share one renewal. Without it a
   * 401 is final.
   */
  readonly refreshAccessToken?: AccessTokenSource;
  /** The fetch implementation; defaults to the global one. */
  readonly fetch?: typeof fetch;
  /** The sleep used between polls and retries; injectable for tests. */
  readonly sleep?: Sleep;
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

/** The account one call is tied to, shared by every attempt at it. */
interface CallAccount {
  /** The account, or null until an attempt holds a token for one. */
  id: string | null;
}

/**
 * Works out how long to wait before repeating a rate-limited read.
 *
 * @param error - The failure.
 * @param attempt - How many times the read was already repeated.
 * @returns The wait in milliseconds, or null when it should not be repeated.
 */
function rateLimitWaitMs(error: unknown, attempt: number): number | null {
  const fallback = RATE_LIMIT_WAITS_MS[attempt];
  if (
    !(error instanceof ApiError) ||
    error.status !== 429 ||
    fallback === undefined
  ) {
    return null;
  }
  const waitMs =
    error.retryAfterSeconds === null
      ? fallback
      : error.retryAfterSeconds * 1000;
  return waitMs <= MAX_RATE_LIMIT_WAIT_MS ? waitMs : null;
}

/**
 * Builds the authenticated request function every API client shares. A 401
 * renews the access token and repeats the call once. A 429 on a GET is
 * repeated after the wait the API asks for, when that wait is short. Every
 * attempt at a call belongs to the account the call was made under.
 *
 * @param connection - Where the API is and how to authenticate to it.
 * @returns The request function. It throws NotSignedInError without sending
 *   anything when there is no token, AccountChangedError instead of sending
 *   again once the account has changed, ApiError on a non-success status,
 *   NetworkError when no answer arrives and DecodeError on an unexpected body.
 */
export function createApiRequester(connection: ApiConnection): ApiRequester {
  const fetchImpl = connection.fetch ?? globalThis.fetch.bind(globalThis);
  const baseUrl = connection.baseUrl.replace(/\/+$/, '');
  const sleep = connection.sleep ?? timerSleep;

  /**
   * Stops a call whose account is no longer the signed-in one.
   *
   * @param path - The API path.
   * @param init - The call's method, body and signal.
   * @param account - The account the call is tied to.
   * @param cause - The refusal the call was answered with, if any.
   * @throws AccountChangedError when the account has changed.
   */
  function assertSameAccount(
    path: string,
    init: ApiRequestInit,
    account: CallAccount,
    cause?: ApiError
  ): void {
    if (account.id !== null && connection.getAccountId() !== account.id) {
      throw new AccountChangedError({
        url: `${baseUrl}${path}`,
        method: init.method,
        cause,
      });
    }
  }

  /**
   * Sends one call and reads its body.
   *
   * @param path - The API path.
   * @param init - The method, body and signal.
   * @param token - The bearer token.
   * @returns The parsed success body.
   * @throws ApiError on a non-success status, NetworkError without an answer.
   */
  async function send(
    path: string,
    init: ApiRequestInit,
    token: string
  ): Promise<unknown> {
    const headers = new Headers({
      Accept: 'application/json',
      Authorization: `Bearer ${token}`,
    });
    const requestInit: RequestInit = {
      method: init.method,
      headers,
      signal: init.signal,
    };
    if (init.body !== undefined) {
      headers.set('Content-Type', 'application/json');
      requestInit.body = JSON.stringify(init.body);
    }
    let response: Response;
    let body: unknown;
    try {
      response = await fetchImpl(`${baseUrl}${path}`, requestInit);
      body = await readJson(response);
    } catch (error) {
      if (init.signal.aborted) {
        throw error;
      }
      throw new NetworkError(error);
    }
    if (!response.ok) {
      throw new ApiError(
        response.status,
        errorDetail(body),
        retryAfterFromHeaders(response.status, response.headers) ?? null
      );
    }
    return body;
  }

  /**
   * Finds a token to replace one the API refused, renewing it unless another
   * call already has.
   *
   * @param refused - The token the API refused.
   * @returns The replacement, or null when there is none.
   */
  async function replaceToken(refused: string): Promise<string | null> {
    if (connection.refreshAccessToken === undefined) {
      return null;
    }
    const current = await connection.getAccessToken();
    return current !== null && current !== refused
      ? current
      : connection.refreshAccessToken();
  }

  /**
   * Sends one call, renewing the access token and repeating it once on a 401.
   *
   * @param path - The API path.
   * @param init - The method, body and signal.
   * @param account - The account the call is tied to, filled in by the first
   *   attempt to hold a token when none was known.
   * @returns The parsed success body.
   * @throws NotSignedInError without a token, AccountChangedError when the
   *   account has changed, or what {@link send} throws.
   */
  async function sendSignedIn(
    path: string,
    init: ApiRequestInit,
    account: CallAccount
  ): Promise<unknown> {
    const token = await connection.getAccessToken();
    assertSameAccount(path, init, account);
    if (token === null) {
      throw new NotSignedInError();
    }
    account.id ??= connection.getAccountId();
    try {
      return await send(path, init, token);
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) {
        throw error;
      }
      assertSameAccount(path, init, account, error);
      const replacement = await replaceToken(token);
      assertSameAccount(path, init, account, error);
      if (replacement === null) {
        throw error;
      }
      return send(path, init, replacement);
    }
  }

  return async <T>(
    path: string,
    init: ApiRequestInit,
    decoder: Decoder<T>
  ): Promise<T> => {
    const account: CallAccount = { id: connection.getAccountId() };
    for (let attempt = 0; ; attempt += 1) {
      let body: unknown;
      try {
        body = await sendSignedIn(path, init, account);
      } catch (error) {
        const waitMs =
          init.method === 'GET' ? rateLimitWaitMs(error, attempt) : null;
        if (waitMs === null) {
          throw error;
        }
        await sleep(waitMs, init.signal);
        continue;
      }
      return decode(decoder, body);
    }
  };
}

/**
 * Builds a query client for one org over the API at `options.baseUrl`.
 *
 * @param orgId - The org every query reads.
 * @param options - Where the API is and how to authenticate to it.
 * @returns The client.
 */
export function createQueryClient(
  orgId: string,
  options: QueryClientOptions
): QueryClient {
  const base = `/v1/orgs/${encodeURIComponent(orgId)}/query`;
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
    return `${base}/${encodeURIComponent(queryId)}/results?${params.toString()}`;
  }

  return {
    startLogSearch: (body, signal) =>
      request(
        `${base}/logs`,
        { method: 'POST', body, signal },
        queryAcceptedDecoder
      ),
    startHistogram: (body, signal) =>
      request(
        `${base}/histograms`,
        { method: 'POST', body, signal },
        queryAcceptedDecoder
      ),
    startTrace: (body, signal) =>
      request(
        `${base}/traces`,
        { method: 'POST', body, signal },
        queryAcceptedDecoder
      ),
    startTraceSearch: (body, signal) =>
      request(
        `${base}/trace-search`,
        { method: 'POST', body, signal },
        queryAcceptedDecoder
      ),
    async waitForQuery(queryId, signal) {
      const deadline = Date.now() + timeoutMs;
      for (let attempt = 0; ; attempt += 1) {
        const status = await request(
          `${base}/${encodeURIComponent(queryId)}`,
          { method: 'GET', signal },
          queryStatusDecoder
        );
        if (status.state === 'succeeded') {
          return status;
        }
        if (status.state === 'failed') {
          throw new QueryFailedError(status.error ?? 'The query failed.');
        }
        if (status.state === 'cancelled') {
          throw new QueryFailedError(
            status.error ??
              'The query was stopped before it finished. Try a narrower time range.'
          );
        }
        if (Date.now() >= deadline) {
          throw new QueryFailedError(
            'The query took too long to finish. The time range is too wide; narrow it and try again.',
            true
          );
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
    readTraceSearchPage: (queryId, pageToken, pageSize, signal) =>
      request(
        resultsPath(queryId, pageToken, pageSize),
        { method: 'GET', signal },
        resultsPageDecoder('trace_search', traceSummaryDecoder)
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
