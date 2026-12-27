/**
 * Builds the queries behind the trace page: the trace lookup and the search
 * for the logs that belong to it.
 *
 * @packageDocumentation
 */

import type { LogSearchBody, TraceBody } from '../api/client';
import type { LogEntry, SpanEntry } from '../api/schemas';
import { MAX_FILTER_VALUES, SEARCH_LIMIT } from '../logs/filters';
import type { WaterfallLayout } from './waterfall';

/** How far either side of the trace to look for its logs, in milliseconds. */
export const LINKED_LOG_MARGIN_MS = 1000;

/**
 * Builds the log search that covers a trace: its services over its time
 * window, widened by a margin. The API has no trace id filter, so the
 * results are narrowed with {@link logsOfTrace}.
 *
 * @param layout - The trace's waterfall layout.
 * @returns The search body, or null for an empty trace.
 */
export function linkedLogSearch(layout: WaterfallLayout): LogSearchBody | null {
  if (layout.rows.length === 0) {
    return null;
  }
  const startMs = layout.startUnixNano / 1e6 - LINKED_LOG_MARGIN_MS;
  const endMs =
    (layout.startUnixNano + layout.durationNs) / 1e6 + LINKED_LOG_MARGIN_MS;
  const services =
    layout.services.length <= MAX_FILTER_VALUES ? layout.services : [];
  return {
    time_range: {
      start: new Date(Math.floor(startMs)).toISOString(),
      end: new Date(Math.ceil(endMs)).toISOString(),
    },
    filter: { services, environments: [], severities: [], text: null },
    limit: SEARCH_LIMIT,
  };
}

/**
 * Keeps the records that carry a trace's id, oldest first.
 *
 * @param logs - Candidate records.
 * @param traceId - The trace id.
 * @returns The trace's records.
 */
export function logsOfTrace(
  logs: readonly LogEntry[],
  traceId: string
): readonly LogEntry[] {
  return logs
    .filter((entry) => entry.traceId === traceId)
    .sort((left, right) => left.timestampUnixNano - right.timestampUnixNano);
}

/**
 * Counts a trace's records per span id.
 *
 * @param logs - The trace's records.
 * @returns The count for each span id that has any.
 */
export function logCountsBySpan(
  logs: readonly LogEntry[]
): ReadonlyMap<string, number> {
  const counts = new Map<string, number>();
  for (const entry of logs) {
    if (entry.spanId !== '') {
      counts.set(entry.spanId, (counts.get(entry.spanId) ?? 0) + 1);
    }
  }
  return counts;
}

/**
 * Finds a span by id.
 *
 * @param spans - The trace's spans.
 * @param spanId - The id, or null.
 * @returns The span, or null when absent.
 */
export function findSpan(
  spans: readonly SpanEntry[],
  spanId: string | null
): SpanEntry | null {
  if (spanId === null) {
    return null;
  }
  return spans.find((span) => span.spanId === spanId) ?? null;
}

/** How far either side of a known instant to look for a trace, in ms. */
export const TRACE_WINDOW_MS = 60 * 60_000;

/**
 * Builds the trace lookup for a trace id.
 *
 * @param traceId - The trace id.
 * @param aroundMs - An instant inside the trace, or null.
 * @returns The request body.
 */
export function traceLookupBody(
  traceId: string,
  aroundMs: number | null
): TraceBody {
  return {
    trace_id: traceId,
    time_range:
      aroundMs === null
        ? null
        : {
            start: new Date(aroundMs - TRACE_WINDOW_MS).toISOString(),
            end: new Date(aroundMs + TRACE_WINDOW_MS).toISOString(),
          },
  };
}
