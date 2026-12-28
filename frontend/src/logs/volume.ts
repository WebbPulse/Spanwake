/**
 * Places log histogram buckets on the searched time range, stacks each
 * bucket by severity and labels the time axis.
 *
 * @packageDocumentation
 */

import type { BucketWidth, TimeRangeBody } from '../api/client';
import { SEVERITIES, type HistogramBucket } from '../api/schemas';
import {
  formatCount,
  formatLocalTimestamp,
  nanosToMillis,
  zoneOffsetMs,
} from '../format';

/** Each bucket width in milliseconds. */
export const BUCKET_MS: Readonly<Record<BucketWidth, number>> = {
  '1m': 60_000,
  '5m': 5 * 60_000,
  '15m': 15 * 60_000,
  '1h': 60 * 60_000,
  '6h': 6 * 60 * 60_000,
  '1d': 24 * 60 * 60_000,
};

/** The stacking order, bottom first, so the most severe records sit lowest. */
export const STACK_BANDS = [
  'FATAL',
  'ERROR',
  'WARN',
  'INFO',
  'DEBUG',
  'TRACE',
  'OTHER',
] as const;

/** One band of a stacked bar: a severity, or `OTHER` for unnamed ones. */
export type StackBand = (typeof STACK_BANDS)[number];

/** One severity's share of a bar. */
export interface BarSegment {
  /** The severity band. */
  readonly band: StackBand;
  /** The records of that band in the bucket. */
  readonly count: number;
  /** Where the segment starts above the baseline, as a percentage of the peak. */
  readonly offsetPercent: number;
  /** How tall it is, as a percentage of the peak. */
  readonly heightPercent: number;
}

/** One bar of the histogram, placed on the range as percentages. */
export interface HistogramBar {
  /** The bucket's start, in Unix nanoseconds. */
  readonly startUnixNano: number;
  /** The bucket's end, in Unix nanoseconds. */
  readonly endUnixNano: number;
  /** The records in it across every severity. */
  readonly count: number;
  /** Where the bar starts across the range, 0 to 100. */
  readonly xPercent: number;
  /** How wide it is, as a percentage of the range. */
  readonly widthPercent: number;
  /** How tall it is, as a percentage of the busiest bucket. */
  readonly heightPercent: number;
  /** Its severities, bottom first, leaving out empty ones. */
  readonly segments: readonly BarSegment[];
}

/** One labelled tick on the time axis. */
export interface AxisTick {
  /** Where the tick sits across the range, 0 to 100. */
  readonly xPercent: number;
  /** The label, such as `14:30` or `Dec 26`. */
  readonly label: string;
}

/**
 * Names the band a severity stacks into.
 *
 * @param severity - The severity the API returned, or null.
 * @returns The matching band, or `OTHER` for a name the console does not know.
 */
export function toStackBand(severity: string | null): StackBand {
  const upper = severity?.toUpperCase();
  return SEVERITIES.find((entry) => entry === upper) ?? 'OTHER';
}

/**
 * Adds each band's counts within every bucket.
 *
 * @param buckets - The rows the API returned, one per bucket and severity.
 * @returns Per-band counts for each bucket start, oldest first.
 */
function groupBuckets(
  buckets: readonly HistogramBucket[]
): ReadonlyMap<number, ReadonlyMap<StackBand, number>> {
  const grouped = new Map<number, Map<StackBand, number>>();
  for (const entry of [...buckets].sort(
    (a, b) => a.bucketStartUnixNano - b.bucketStartUnixNano
  )) {
    const bands =
      grouped.get(entry.bucketStartUnixNano) ?? new Map<StackBand, number>();
    const band = toStackBand(entry.severity);
    bands.set(band, (bands.get(band) ?? 0) + entry.count);
    grouped.set(entry.bucketStartUnixNano, bands);
  }
  return grouped;
}

/**
 * Stacks one bucket's bands from the baseline up.
 *
 * @param bands - The bucket's per-band counts.
 * @param peak - The busiest bucket's total.
 * @returns The segments, bottom first.
 */
function stack(
  bands: ReadonlyMap<StackBand, number>,
  peak: number
): readonly BarSegment[] {
  let offset = 0;
  return STACK_BANDS.flatMap((band) => {
    const count = bands.get(band) ?? 0;
    if (count === 0) {
      return [];
    }
    const heightPercent = (count / peak) * 100;
    const segment = { band, count, offsetPercent: offset, heightPercent };
    offset += heightPercent;
    return [segment];
  });
}

/**
 * Places histogram buckets on a time range, one stacked bar per bucket.
 *
 * @param buckets - The non-empty buckets the API returned, one row per
 *   severity when the histogram is split by severity.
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
  const grouped = groupBuckets(buckets);
  const totals = [...grouped.values()].map((bands) =>
    [...bands.values()].reduce((sum, count) => sum + count, 0)
  );
  const peak = Math.max(1, ...totals);
  return [...grouped.entries()].map(([startUnixNano, bands]) => {
    const count = [...bands.values()].reduce((sum, value) => sum + value, 0);
    const offsetMs = nanosToMillis(startUnixNano) - startMs;
    const xPercent = Math.max(0, (offsetMs / spanMs) * 100);
    const endPercent = Math.min(
      100,
      ((offsetMs + BUCKET_MS[bucket]) / spanMs) * 100
    );
    return {
      startUnixNano,
      endUnixNano: startUnixNano + BUCKET_MS[bucket] * 1e6,
      count,
      xPercent,
      widthPercent: Math.max(endPercent - xPercent, 0),
      heightPercent: (count / peak) * 100,
      segments: stack(bands, peak),
    };
  });
}

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

/** The tick spacings the axis picks from, narrowest first. */
const TICK_STEPS_MS: readonly number[] = [
  MINUTE_MS,
  2 * MINUTE_MS,
  5 * MINUTE_MS,
  10 * MINUTE_MS,
  15 * MINUTE_MS,
  30 * MINUTE_MS,
  HOUR_MS,
  2 * HOUR_MS,
  3 * HOUR_MS,
  6 * HOUR_MS,
  12 * HOUR_MS,
  DAY_MS,
  2 * DAY_MS,
  7 * DAY_MS,
];

/** The most ticks the axis draws. */
const MAX_TICKS = 6;

/**
 * Formats one tick's label at the precision its spacing needs.
 *
 * @param ms - The tick's instant in milliseconds.
 * @param stepMs - The spacing between ticks.
 * @param spanMs - The range's length.
 * @param timeZone - The IANA time zone; the browser's own when left out.
 * @returns Minutes for short ranges, a date and time across days, and a date
 *   alone for day-wide ticks.
 */
function tickLabel(
  ms: number,
  stepMs: number,
  spanMs: number,
  timeZone: string | undefined
): string {
  const zone = timeZone === undefined ? {} : { timeZone };
  const date = new Date(ms);
  const day = new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    ...zone,
  }).format(date);
  if (stepMs >= DAY_MS) {
    return day;
  }
  const time = new Intl.DateTimeFormat('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    ...zone,
  }).format(date);
  return spanMs > DAY_MS ? `${day} ${time}` : time;
}

/**
 * Picks evenly spaced, round-numbered ticks across a range in local time.
 *
 * @param range - The searched range.
 * @param timeZone - The IANA time zone; the browser's own when left out.
 * @returns At most six ticks, oldest first.
 */
export function axisTicks(
  range: TimeRangeBody,
  timeZone?: string
): readonly AxisTick[] {
  const startMs = Date.parse(range.start);
  const endMs = Date.parse(range.end);
  const spanMs = endMs - startMs;
  if (!(spanMs > 0)) {
    return [];
  }
  const stepMs =
    TICK_STEPS_MS.find((step) => spanMs / step <= MAX_TICKS) ??
    Math.ceil(spanMs / MAX_TICKS / DAY_MS) * DAY_MS;
  const offsetMs = zoneOffsetMs(startMs, timeZone);
  const ticks: AxisTick[] = [];
  for (
    let localMs = Math.ceil((startMs + offsetMs) / stepMs) * stepMs;
    localMs - offsetMs <= endMs;
    localMs += stepMs
  ) {
    const ms = localMs - offsetMs;
    ticks.push({
      xPercent: ((ms - startMs) / spanMs) * 100,
      label: tickLabel(ms, stepMs, spanMs, timeZone),
    });
  }
  return ticks;
}

/**
 * Describes one bar in words: its time span, total and severities.
 *
 * @param bar - The bar.
 * @param noun - What the bar counts, in the singular.
 * @param bySeverity - Whether to break the total down by severity.
 * @returns The description.
 */
export function describeBar(
  bar: HistogramBar,
  noun = 'log',
  bySeverity = true
): string {
  const bands = bySeverity
    ? bar.segments
        .map((segment) => `${formatCount(segment.count)} ${segment.band}`)
        .join(', ')
    : '';
  return `${formatLocalTimestamp(bar.startUnixNano)} to ${formatLocalTimestamp(bar.endUnixNano)}: ${formatCount(bar.count)} ${noun}${bar.count === 1 ? '' : 's'}${bands === '' ? '' : ` (${bands})`}`;
}
