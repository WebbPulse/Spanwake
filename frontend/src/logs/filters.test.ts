import { describe, expect, it } from 'vitest';
import {
  DEFAULT_LOG_SEARCH,
  parseLogSearch,
  resolveTimeRange,
  toHistogramBody,
  toLogSearchBody,
  writeLogSearch,
  type LogSearchState,
} from './filters';

describe('log search filter state', () => {
  it('round-trips through URL parameters', () => {
    const state: LogSearchState = {
      text: 'payment failed',
      severities: ['WARN', 'ERROR'],
      services: ['checkout', 'api'],
      environments: ['production'],
      range: '24h',
      until: '2026-12-26T10:00:00.000Z',
    };
    const params = new URLSearchParams();

    writeLogSearch(state, params);

    expect(parseLogSearch(params)).toEqual(state);
  });

  it('leaves defaults out of the URL', () => {
    const params = new URLSearchParams('view=logs');

    writeLogSearch(DEFAULT_LOG_SEARCH, params);

    expect(params.toString()).toBe('view=logs');
  });

  it('drops invalid severities, ranges and instants, and de-duplicates lists', () => {
    const state = parseLogSearch(
      new URLSearchParams(
        'severity=error,LOUD,warn&range=3w&until=yesterday&service=a,,a, b'
      )
    );

    expect(state).toEqual({
      ...DEFAULT_LOG_SEARCH,
      severities: ['ERROR', 'WARN'],
      services: ['a', 'b'],
    });
  });

  it('resolves the range against until, or against now when unpinned', () => {
    const now = new Date('2026-12-26T12:00:00.000Z');

    expect(
      resolveTimeRange({ ...DEFAULT_LOG_SEARCH, range: '15m' }, now)
    ).toEqual({
      start: '2026-12-26T11:45:00.000Z',
      end: '2026-12-26T12:00:00.000Z',
    });
    expect(
      resolveTimeRange(
        {
          ...DEFAULT_LOG_SEARCH,
          range: '1h',
          until: '2026-12-25T00:00:00.000Z',
        },
        now
      )
    ).toEqual({
      start: '2026-12-24T23:00:00.000Z',
      end: '2026-12-25T00:00:00.000Z',
    });
  });

  it('builds search and histogram bodies the API accepts', () => {
    const range = { start: 'a', end: 'b' };
    const state: LogSearchState = {
      ...DEFAULT_LOG_SEARCH,
      range: '7d',
      text: 'boom',
      severities: ['FATAL'],
    };

    expect(toLogSearchBody(state, range)).toEqual({
      time_range: range,
      filter: {
        services: [],
        environments: [],
        severities: ['FATAL'],
        text: 'boom',
      },
      limit: 1000,
    });
    expect(toHistogramBody({ ...state, text: '' }, range)).toEqual({
      time_range: range,
      filter: {
        services: [],
        environments: [],
        severities: ['FATAL'],
        text: null,
      },
      bucket: '6h',
    });
  });
});
