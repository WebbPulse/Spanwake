/**
 * Test fixtures: log records, spans and a stubbed query client.
 *
 * @packageDocumentation
 */

import { vi } from 'vitest';
import type { QueryClient } from '../api/client';
import type {
  LogEntry,
  QueryAccepted,
  QueryStatus,
  SpanEntry,
  TraceSummary,
} from '../api/schemas';

/**
 * A fixed instant every fixture is near, in Unix nanoseconds. It is small
 * enough that nanosecond offsets from it stay exact as doubles.
 */
export const BASE_NANO = 1_000_000_000_000_000;

/**
 * Builds a log record.
 *
 * @param overrides - Fields to change from the defaults.
 * @returns The record.
 */
export function makeLog(overrides: Partial<LogEntry> = {}): LogEntry {
  return {
    timestampUnixNano: BASE_NANO,
    projectId: 'proj-1',
    service: 'checkout',
    environment: 'production',
    severity: 'INFO',
    body: 'order placed',
    traceId: '',
    spanId: '',
    scopeName: '',
    attributes: {},
    resource: {},
    ...overrides,
  };
}

/**
 * Builds a span.
 *
 * @param overrides - Fields to change from the defaults.
 * @returns The span.
 */
export function makeSpan(overrides: Partial<SpanEntry> = {}): SpanEntry {
  return {
    timestampUnixNano: BASE_NANO,
    durationNs: 1_000_000,
    service: 'checkout',
    environment: 'production',
    traceId: 'a'.repeat(32),
    spanId: '1'.repeat(16),
    parentSpanId: '',
    name: 'GET /cart',
    kind: 'server',
    status: 'ok',
    statusMessage: '',
    attributes: {},
    resource: {},
    events: [],
    links: [],
    ...overrides,
  };
}

/**
 * Builds a trace search result.
 *
 * @param overrides - Fields to change from the defaults.
 * @returns The trace summary.
 */
export function makeTraceSummary(
  overrides: Partial<TraceSummary> = {}
): TraceSummary {
  return {
    traceId: 'a'.repeat(32),
    rootService: 'checkout',
    rootOperation: 'GET /cart',
    startUnixNano: BASE_NANO,
    durationNs: 1_000_000,
    spanCount: 3,
    errorCount: 0,
    ...overrides,
  };
}

/**
 * Builds an accepted query.
 *
 * @param queryId - The id.
 * @returns The accepted query.
 */
export function accepted(queryId: string): QueryAccepted {
  return { queryId, shape: 'log_search', state: 'queued' };
}

/**
 * Builds a succeeded query status.
 *
 * @param queryId - The id.
 * @returns The status.
 */
export function succeeded(queryId: string): QueryStatus {
  return {
    queryId,
    shape: 'log_search',
    state: 'succeeded',
    bytesScanned: 0,
    error: null,
  };
}

/**
 * Rejects a call the test did not stub.
 *
 * @returns A rejected promise.
 */
function unstubbed(): Promise<never> {
  return Promise.reject(new Error('This call is not stubbed.'));
}

/**
 * Builds a query client whose calls are mocks, rejecting unless stubbed.
 *
 * @param overrides - The methods the test stubs.
 * @returns The client.
 */
export function makeClient(overrides: Partial<QueryClient> = {}): QueryClient {
  return {
    startLogSearch: vi.fn(unstubbed),
    startHistogram: vi.fn(unstubbed),
    startTrace: vi.fn(unstubbed),
    startTraceSearch: vi.fn(unstubbed),
    waitForQuery: vi.fn((queryId: string) =>
      Promise.resolve(succeeded(queryId))
    ),
    readLogPage: vi.fn(unstubbed),
    readTracePage: vi.fn(unstubbed),
    readTraceSearchPage: vi.fn(unstubbed),
    readHistogramPage: vi.fn(unstubbed),
    ...overrides,
  };
}
