/**
 * Places log histogram buckets on the searched time range.
 *
 * @packageDocumentation
 */

import type { BucketWidth, TimeRangeBody } from '../api/client';
import type { HistogramBucket } from '../api/schemas';
import { nanosToMillis } from '../format';

/** Each bucket width in milliseconds. */
export const BUCKET_MS: Readonly<Record<BucketWidth, number>> = {
  '1m': 60_000,
  '5m': 5 * 60_000,
  '15m': 15 * 60_000,
  '1h': 60 * 60_000,
  '6h': 6 * 60 * 60_000,
  '1d': 24 * 60 * 60_000,
};

/** One bar of the histogram, placed on the range as percentages. */
export interface HistogramBar {
  /** The bucket's start, in Unix nanoseconds. */
  readonly startUnixNano: number;
  /** The records in it. */
  readonly count: number;
  /** Where the bar starts across the range, 0 to 100. */
  readonly xPercent: number;
  /** How wide it is, as a percentage of the range. */
  readonly widthPercent: number;
  /** How tall it is, as a percentage of the busiest bucket. */
  readonly heightPercent: number;
}

/**
 * Places histogram buckets on a time range.
 *
 * @param buckets - The non-empty buckets the API returned.
 * @param range - The searched range.
 * @param bucket - The bucket width.
 * @returns One bar per bucket, clipped to the range.
 */
export function layoutHistogram(
  buckets: readonly HistogramBucket[],
  range: TimeRangeBody,
  bucket: BucketWidth
): readonly HistogramBar[] {
  const startMs = Date.parse(range.start);
  const spanMs = Math.max(Date.parse(range.end) - startMs, 1);
  const peak = Math.max(1, ...buckets.map((entry) => entry.count));
  return buckets.map((entry) => {
    const offsetMs = nanosToMillis(entry.bucketStartUnixNano) - startMs;
    const xPercent = Math.max(0, (offsetMs / spanMs) * 100);
    const endPercent = Math.min(
      100,
      ((offsetMs + BUCKET_MS[bucket]) / spanMs) * 100
    );
    return {
      startUnixNano: entry.bucketStartUnixNano,
      count: entry.count,
      xPercent,
      widthPercent: Math.max(endPercent - xPercent, 0),
      heightPercent: (entry.count / peak) * 100,
    };
  });
}
