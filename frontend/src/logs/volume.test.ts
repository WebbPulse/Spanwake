import { describe, expect, it } from 'vitest';
import { layoutHistogram } from './volume';

const START_MS = Date.parse('2026-12-26T00:00:00.000Z');

describe('layoutHistogram', () => {
  it('places buckets on the range and scales them to the busiest', () => {
    const range = {
      start: new Date(START_MS).toISOString(),
      end: new Date(START_MS + 10 * 60_000).toISOString(),
    };

    const bars = layoutHistogram(
      [
        { bucketStartUnixNano: START_MS * 1e6, count: 5 },
        { bucketStartUnixNano: (START_MS + 5 * 60_000) * 1e6, count: 10 },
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
      [{ bucketStartUnixNano: (START_MS - 30 * 60_000) * 1e6, count: 1 }],
      range,
      '1h'
    );

    expect(bar?.xPercent).toBe(0);
    expect(bar?.widthPercent).toBeCloseTo(50);
  });
});
