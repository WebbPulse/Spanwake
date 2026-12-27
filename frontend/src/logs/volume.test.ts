import { describe, expect, it } from 'vitest';
import { axisTicks, layoutHistogram, toStackBand } from './volume';

const START_MS = Date.parse('2026-12-26T00:00:00.000Z');

describe('layoutHistogram', () => {
  it('places buckets on the range and scales them to the busiest', () => {
    const range = {
      start: new Date(START_MS).toISOString(),
      end: new Date(START_MS + 10 * 60_000).toISOString(),
    };

    const bars = layoutHistogram(
      [
        { bucketStartUnixNano: START_MS * 1e6, count: 5, severity: null },
        {
          bucketStartUnixNano: (START_MS + 5 * 60_000) * 1e6,
          count: 10,
          severity: null,
        },
      ],
      range,
      '1m'
    );

    expect(
      bars.map((bar) => [bar.xPercent, bar.widthPercent, bar.heightPercent])
    ).toEqual([
      [0, 10, 50],
      [50, 10, 100],
    ]);
  });

  it('clips a bucket that starts before the range', () => {
    const range = {
      start: new Date(START_MS).toISOString(),
      end: new Date(START_MS + 60 * 60_000).toISOString(),
    };

    const [bar] = layoutHistogram(
      [
        {
          bucketStartUnixNano: (START_MS - 30 * 60_000) * 1e6,
          count: 1,
          severity: null,
        },
      ],
      range,
      '1h'
    );

    expect(bar?.xPercent).toBe(0);
    expect(bar?.widthPercent).toBeCloseTo(50);
  });
});

describe('severity stacking', () => {
  const range = {
    start: new Date(START_MS).toISOString(),
    end: new Date(START_MS + 2 * 60_000).toISOString(),
  };
  const first = START_MS * 1e6;
  const second = (START_MS + 60_000) * 1e6;

  it('stacks each bucket by severity, most severe at the bottom', () => {
    const [busy, quiet] = layoutHistogram(
      [
        { bucketStartUnixNano: first, count: 6, severity: 'INFO' },
        { bucketStartUnixNano: first, count: 2, severity: 'ERROR' },
        { bucketStartUnixNano: first, count: 2, severity: 'FATAL' },
        { bucketStartUnixNano: second, count: 5, severity: 'WARN' },
      ],
      range,
      '1m'
    );

    expect(busy?.count).toBe(10);
    expect(busy?.heightPercent).toBe(100);
    expect(
      busy?.segments.map((segment) => [
        segment.band,
        segment.count,
        segment.offsetPercent,
        segment.heightPercent,
      ])
    ).toEqual([
      ['FATAL', 2, 0, 20],
      ['ERROR', 2, 20, 20],
      ['INFO', 6, 40, 60],
    ]);
    expect(quiet?.heightPercent).toBe(50);
    expect(quiet?.segments).toEqual([
      { band: 'WARN', count: 5, offsetPercent: 0, heightPercent: 50 },
    ]);
    expect(busy?.endUnixNano).toBe(second);
  });

  it('puts unnamed and unknown severities in their own band on top', () => {
    const [bar] = layoutHistogram(
      [
        { bucketStartUnixNano: first, count: 1, severity: 'notice' },
        { bucketStartUnixNano: first, count: 1, severity: null },
        { bucketStartUnixNano: first, count: 2, severity: 'debug' },
      ],
      range,
      '1m'
    );

    expect(
      bar?.segments.map((segment) => [segment.band, segment.count])
    ).toEqual([
      ['DEBUG', 2],
      ['OTHER', 2],
    ]);
    expect(toStackBand('warn')).toBe('WARN');
    expect(toStackBand('WARNING')).toBe('OTHER');
  });
});

describe('axisTicks', () => {
  /**
   * Builds a range of the given length ending at a fixed instant.
   *
   * @param ms - The range's length.
   * @returns The range.
   */
  function rangeOf(ms: number): { start: string; end: string } {
    const end = Date.parse('2026-12-26T12:00:00.000Z');
    return {
      start: new Date(end - ms).toISOString(),
      end: new Date(end).toISOString(),
    };
  }

  it('labels short ranges in minutes on round boundaries', () => {
    expect(axisTicks(rangeOf(15 * 60_000), 'UTC')).toEqual([
      { xPercent: 0, label: '11:45' },
      { xPercent: (5 / 15) * 100, label: '11:50' },
      { xPercent: (10 / 15) * 100, label: '11:55' },
      { xPercent: 100, label: '12:00' },
    ]);
  });

  it("labels a day in hours, in the viewer's time zone", () => {
    expect(
      axisTicks(rangeOf(24 * 60 * 60_000), 'America/Los_Angeles').map(
        (tick) => tick.label
      )
    ).toEqual(['06:00', '12:00', '18:00', '00:00']);
  });

  it('labels a week in days', () => {
    expect(
      axisTicks(rangeOf(7 * 24 * 60 * 60_000), 'UTC').map((tick) => tick.label)
    ).toEqual(['Dec 21', 'Dec 23', 'Dec 25']);
  });

  it('adds the date to hour ticks once a range spans more than a day', () => {
    expect(
      axisTicks(rangeOf(36 * 60 * 60_000), 'UTC').map((tick) => tick.label)
    ).toEqual([
      'Dec 25 00:00',
      'Dec 25 06:00',
      'Dec 25 12:00',
      'Dec 25 18:00',
      'Dec 26 00:00',
      'Dec 26 06:00',
      'Dec 26 12:00',
    ]);
  });

  it('draws nothing for an empty range', () => {
    expect(axisTicks(rangeOf(0), 'UTC')).toEqual([]);
  });
});
