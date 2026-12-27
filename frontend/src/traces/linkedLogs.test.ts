import { describe, expect, it } from 'vitest';
import { BASE_NANO, makeLog, makeSpan } from '../test/fixtures';
import {
  linkedLogSearch,
  logCountsBySpan,
  logsOfTrace,
  traceLookupBody,
} from './linkedLogs';
import { layoutWaterfall } from './waterfall';

const TRACE = 'a'.repeat(32);

describe('trace queries', () => {
  it('searches the trace services over its window widened by a second', () => {
    const layout = layoutWaterfall([
      makeSpan({ spanId: 'r', durationNs: 2_000_000_000 }),
      makeSpan({ spanId: 'c', parentSpanId: 'r', service: 'db' }),
    ]);
    const startMs = BASE_NANO / 1e6;

    expect(linkedLogSearch(layout)).toEqual({
      time_range: {
        start: new Date(startMs - 1000).toISOString(),
        end: new Date(startMs + 3000).toISOString(),
      },
      filter: {
        services: ['checkout', 'db'],
        environments: [],
        severities: [],
        text: null,
      },
      limit: 1000,
    });
    expect(linkedLogSearch(layoutWaterfall([]))).toBeNull();
  });

  it('keeps only the trace logs, oldest first, and counts them per span', () => {
    const logs = logsOfTrace(
      [
        makeLog({
          traceId: TRACE,
          spanId: 's1',
          timestampUnixNano: BASE_NANO + 2,
          body: 'second',
        }),
        makeLog({ traceId: 'other', spanId: 's1', body: 'elsewhere' }),
        makeLog({
          traceId: TRACE,
          spanId: 's1',
          timestampUnixNano: BASE_NANO + 1,
          body: 'first',
        }),
        makeLog({
          traceId: TRACE,
          spanId: '',
          timestampUnixNano: BASE_NANO + 3,
          body: 'unscoped',
        }),
      ],
      TRACE
    );

    expect(logs.map((entry) => entry.body)).toEqual([
      'first',
      'second',
      'unscoped',
    ]);
    expect([...logCountsBySpan(logs)]).toEqual([['s1', 2]]);
  });

  it('looks a trace up around a known instant, or over the default lookback', () => {
    expect(traceLookupBody(TRACE, null)).toEqual({
      trace_id: TRACE,
      time_range: null,
    });
    expect(
      traceLookupBody(TRACE, Date.parse('2026-12-26T12:00:00.000Z'))
    ).toEqual({
      trace_id: TRACE,
      time_range: {
        start: '2026-12-26T11:00:00.000Z',
        end: '2026-12-26T13:00:00.000Z',
      },
    });
  });
});
