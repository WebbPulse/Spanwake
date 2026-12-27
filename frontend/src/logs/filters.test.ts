import { describe, expect, it } from 'vitest';
import {
  DEFAULT_LOG_SEARCH,
  histogramBucket,
  parseLogSearch,
  resolveTimeRange,
  toHistogramBody,
  toLogSearchBody,
  writeLogSearch,
  type LogSearchState,
  widenSearch,
} from './filters';

describe('log search filter state', () => {
  it('round-trips through URL parameters', () => {
    const state: LogSearchState = {
      text: 'payment failed',
      severities: ['WARN', 'ERROR'],
      services: ['checkout', 'api'],
      environments: ['production'],
      range: '24h',
      since: '2026-12-26T09:30:00.000Z',
      until: '2026-12-26T10:00:00.000Z',
      orgId: 'org_1',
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

  it('drops a malformed org id', () => {
    expect(parseLogSearch(new URLSearchParams('org=../x')).orgId).toBeNull();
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
      group_by: 'severity',
    });
  });

  it('searches a dragged range exactly, with a bucket that keeps bars readable', () => {
    const state: LogSearchState = {
      ...DEFAULT_LOG_SEARCH,
      range: '7d',
      since: '2026-12-26T10:00:00.000Z',
      until: '2026-12-26T10:30:00.000Z',
    };
    const range = resolveTimeRange(state, new Date('2026-12-27T00:00:00Z'));

    expect(range).toEqual({
      start: '2026-12-26T10:00:00.000Z',
      end: '2026-12-26T10:30:00.000Z',
    });
    expect(histogramBucket(state, range)).toBe('1m');
    expect(
      histogramBucket(
        { ...state, since: '2026-12-20T10:30:00.000Z' },
        { start: '2026-12-20T10:30:00.000Z', end: '2026-12-26T10:30:00.000Z' }
      )
    ).toBe('6h');
    expect(histogramBucket({ ...state, since: null }, range)).toBe('6h');
  });

  it('ignores a dragged start that is missing its end or comes after it', () => {
    expect(
      parseLogSearch(new URLSearchParams('since=2026-12-26T10:00:00Z')).since
    ).toBeNull();
    expect(
      parseLogSearch(
        new URLSearchParams(
          'since=2026-12-26T11:00:00Z&until=2026-12-26T10:00:00Z'
        )
      ).since
    ).toBeNull();
  });
});

describe('widenSearch', () => {
  it('drops every filter and keeps the time range', () => {
    const search = {
      ...DEFAULT_LOG_SEARCH,
      text: 'declined',
      services: ['payments'],
      range: '6h' as const,
    };

    expect(widenSearch(search)).toEqual({
      label: 'Clear filters',
      search: { ...DEFAULT_LOG_SEARCH, range: '6h' },
    });
  });

  it('steps an unfiltered search to the next longer range', () => {
    expect(widenSearch({ ...DEFAULT_LOG_SEARCH, range: '1h' })).toEqual({
      label: 'Search the last 6h',
      search: { ...DEFAULT_LOG_SEARCH, range: '6h' },
    });
  });

  it('widens a custom range to seven days', () => {
    const custom = {
      ...DEFAULT_LOG_SEARCH,
      since: '2026-12-26T11:00:00.000Z',
      until: '2026-12-26T11:05:00.000Z',
    };

    expect(widenSearch(custom)).toEqual({
      label: 'Search the last 7d',
      search: { ...DEFAULT_LOG_SEARCH, range: '7d' },
    });
  });

  it('offers nothing past the longest range', () => {
    expect(widenSearch({ ...DEFAULT_LOG_SEARCH, range: '7d' })).toBeNull();
  });
});
