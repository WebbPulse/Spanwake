/**
 * The query API's response shapes and the decoders that validate them.
 *
 * @packageDocumentation
 */

import { isWebbPulseErrorBody } from '@webbpulse/api-client';
import {
  array,
  isRecord,
  nullableString,
  number,
  object,
  oneOf,
  string,
  stringRecord,
  withDefault,
  type Decoder,
} from './decode';

/** The query shapes the API runs. */
export const QUERY_SHAPES = [
  'log_search',
  'trace_search',
  'trace',
  'histogram',
  'error_counts',
  'latency_percentiles',
] as const;

/** One query shape. */
export type QueryShape = (typeof QUERY_SHAPES)[number];

/** Where a query is in its life. */
export const QUERY_STATES = [
  'queued',
  'running',
  'succeeded',
  'failed',
  'cancelled',
] as const;

/** One query state. */
export type QueryState = (typeof QUERY_STATES)[number];

/** The OTel severity bands a log search filters by. */
export const SEVERITIES = [
  'TRACE',
  'DEBUG',
  'INFO',
  'WARN',
  'ERROR',
  'FATAL',
] as const;

/** One severity band. */
export type Severity = (typeof SEVERITIES)[number];

/** A string-to-string attribute map. */
export type Attributes = Readonly<Record<string, string>>;

/** A started query. */
export interface QueryAccepted {
  /** The id to poll and page with. */
  readonly queryId: string;
  /** The query shape. */
  readonly shape: QueryShape;
  /** Its state when the response was sent. */
  readonly state: QueryState;
}

/** A query's state and cost. */
export interface QueryStatus {
  /** The query id. */
  readonly queryId: string;
  /** The query shape. */
  readonly shape: QueryShape;
  /** Where it is. */
  readonly state: QueryState;
  /** The bytes the engine read. */
  readonly bytesScanned: number;
  /** Why it failed, when it did. */
  readonly error: string | null;
}

/** One log record. */
export interface LogEntry {
  /** When the event happened, in Unix nanoseconds. */
  readonly timestampUnixNano: number;
  /** The owning project, or empty. */
  readonly projectId: string;
  /** The emitting service. */
  readonly service: string;
  /** The deployment environment, or empty. */
  readonly environment: string;
  /** The severity name, such as `WARN`. */
  readonly severity: string;
  /** The message. */
  readonly body: string;
  /** The correlated trace id, or empty. */
  readonly traceId: string;
  /** The correlated span id, or empty. */
  readonly spanId: string;
  /** The instrumentation scope, or empty. */
  readonly scopeName: string;
  /** The record attributes. */
  readonly attributes: Attributes;
  /** The resource attributes. */
  readonly resource: Attributes;
}

/** One event recorded on a span. */
export interface SpanEvent {
  /** When it happened, in Unix nanoseconds. */
  readonly timestampUnixNano: number;
  /** The event name, such as `exception`. */
  readonly name: string;
  /** The event attributes. */
  readonly attributes: Attributes;
}

/** One link from a span to another span. */
export interface SpanLink {
  /** The linked trace id. */
  readonly traceId: string;
  /** The linked span id. */
  readonly spanId: string;
}

/** One span of a trace. */
export interface SpanEntry {
  /** When the span started, in Unix nanoseconds. */
  readonly timestampUnixNano: number;
  /** How long it ran, in nanoseconds. */
  readonly durationNs: number;
  /** The emitting service. */
  readonly service: string;
  /** The deployment environment, or empty. */
  readonly environment: string;
  /** The trace id. */
  readonly traceId: string;
  /** The span id. */
  readonly spanId: string;
  /** The parent span id, or empty for a root. */
  readonly parentSpanId: string;
  /** The operation name. */
  readonly name: string;
  /** The span kind, such as `server`. */
  readonly kind: string;
  /** The status code, such as `error`. */
  readonly status: string;
  /** The status description, or empty. */
  readonly statusMessage: string;
  /** The span attributes. */
  readonly attributes: Attributes;
  /** The resource attributes. */
  readonly resource: Attributes;
  /** The events recorded on the span. */
  readonly events: readonly SpanEvent[];
  /** The span's links. */
  readonly links: readonly SpanLink[];
}

/** One trace found by a trace search, described by its root span. */
export interface TraceSummary {
  /** The trace id. */
  readonly traceId: string;
  /** The service that emitted the root span. */
  readonly rootService: string;
  /** The root span's name. */
  readonly rootOperation: string;
  /** When the root span started, in Unix nanoseconds. */
  readonly startUnixNano: number;
  /** How long the root span ran, in nanoseconds. */
  readonly durationNs: number;
  /** The trace's spans that started in the searched range. */
  readonly spanCount: number;
  /** Those spans whose status is error. */
  readonly errorCount: number;
}

/** One histogram bucket; empty buckets are omitted by the API. */
export interface HistogramBucket {
  /** The bucket's start, in Unix nanoseconds. */
  readonly bucketStartUnixNano: number;
  /** The matching records in it, or of {@link HistogramBucket.severity}. */
  readonly count: number;
  /** The severity counted when the histogram is split by severity. */
  readonly severity: string | null;
}

/**
 * One page of a query's results.
 *
 * @template T - The item type.
 */
export interface ResultsPage<T> {
  /** The items on this page. */
  readonly items: readonly T[];
  /** The token for the next page, or null on the last. */
  readonly nextPageToken: string | null;
}

const optionalString = withDefault(string, '');

/** Decodes a started query. */
export const queryAcceptedDecoder: Decoder<QueryAccepted> = object((field) => ({
  queryId: field('query_id', string),
  shape: field('shape', oneOf(QUERY_SHAPES)),
  state: field('state', oneOf(QUERY_STATES)),
}));

/** Decodes a query status. */
export const queryStatusDecoder: Decoder<QueryStatus> = object((field) => ({
  queryId: field('query_id', string),
  shape: field('shape', oneOf(QUERY_SHAPES)),
  state: field('state', oneOf(QUERY_STATES)),
  bytesScanned: field('bytes_scanned', number),
  error: field('error', nullableString),
}));

/** Decodes one log record. */
export const logEntryDecoder: Decoder<LogEntry> = object((field) => ({
  timestampUnixNano: field('timestamp_unix_nano', number),
  projectId: field('project_id', optionalString),
  service: field('service', string),
  environment: field('environment', string),
  severity: field('severity', string),
  body: field('body', string),
  traceId: field('trace_id', string),
  spanId: field('span_id', string),
  scopeName: field('scope_name', optionalString),
  attributes: field('attributes', stringRecord),
  resource: field('resource', stringRecord),
}));

const spanEventDecoder: Decoder<SpanEvent> = object((field) => ({
  timestampUnixNano: field('timestamp_unix_nano', number),
  name: field('name', string),
  attributes: field('attributes', stringRecord),
}));

const spanLinkDecoder: Decoder<SpanLink> = object((field) => ({
  traceId: field('trace_id', string),
  spanId: field('span_id', string),
}));

/** Decodes one span. */
export const spanEntryDecoder: Decoder<SpanEntry> = object((field) => ({
  timestampUnixNano: field('timestamp_unix_nano', number),
  durationNs: field('duration_ns', number),
  service: field('service', string),
  environment: field('environment', string),
  traceId: field('trace_id', string),
  spanId: field('span_id', string),
  parentSpanId: field('parent_span_id', string),
  name: field('name', string),
  kind: field('kind', withDefault(string, 'unspecified')),
  status: field('status', string),
  statusMessage: field('status_message', optionalString),
  attributes: field('attributes', stringRecord),
  resource: field('resource', stringRecord),
  events: field('events', withDefault(array(spanEventDecoder), [])),
  links: field('links', withDefault(array(spanLinkDecoder), [])),
}));

/** Decodes one trace summary. */
export const traceSummaryDecoder: Decoder<TraceSummary> = object((field) => ({
  traceId: field('trace_id', string),
  rootService: field('root_service', string),
  rootOperation: field('root_operation', string),
  startUnixNano: field('start_unix_nano', number),
  durationNs: field('duration_ns', number),
  spanCount: field('span_count', number),
  errorCount: field('error_count', number),
}));

/** Decodes one histogram bucket. */
export const histogramBucketDecoder: Decoder<HistogramBucket> = object(
  (field) => ({
    bucketStartUnixNano: field('bucket_start_unix_nano', number),
    count: field('count', number),
    severity: field('severity', withDefault(nullableString, null)),
  })
);

/**
 * Builds a decoder for one results page of a given shape.
 *
 * @param shape - The shape the page must declare.
 * @param item - The decoder for one item.
 * @returns The page decoder.
 */
export function resultsPageDecoder<T>(
  shape: QueryShape,
  item: Decoder<T>
): Decoder<ResultsPage<T>> {
  return object((field) => {
    field('shape', oneOf([shape]));
    return {
      items: field('items', array(item)),
      nextPageToken: field('next_page_token', nullableString),
    };
  });
}

/**
 * Pulls a human-readable message out of an API error body.
 *
 * @param body - The parsed error body, if it parsed.
 * @returns FastAPI's `detail` when it is a string, the `message` of a
 *   structured `detail`, otherwise null.
 */
export function errorDetail(body: unknown): string | null {
  if (isWebbPulseErrorBody(body)) {
    return body.message;
  }
  if (!isRecord(body)) {
    return null;
  }
  const detail = body['detail'];
  if (typeof detail === 'string') {
    return detail;
  }
  if (isRecord(detail) && typeof detail['message'] === 'string') {
    return detail['message'];
  }
  return null;
}
