/**
 * The log volume histogram above the search results.
 *
 * @packageDocumentation
 */

import { formatCount, formatLocalTimestamp } from '../format';
import type { HistogramBar } from './volume';

/** Props for {@link Histogram}. */
export interface HistogramProps {
  /** The bars to draw. */
  readonly bars: readonly HistogramBar[];
  /** The total the bars add up to. */
  readonly total: number;
}

/**
 * Draws log volume over the searched range.
 *
 * @param props - The bars and their total.
 * @returns The chart figure.
 */
export function Histogram({ bars, total }: HistogramProps) {
  return (
    <figure className="sw-histogram">
      <svg
        viewBox="0 0 100 40"
        preserveAspectRatio="none"
        role="img"
        aria-label={`${formatCount(total)} logs over the selected range`}
      >
        {bars.map((bar) => (
          <rect
            key={bar.startUnixNano}
            x={bar.xPercent}
            width={Math.max(bar.widthPercent - 0.15, 0.2)}
            y={40 - (bar.heightPercent * 40) / 100}
            height={(bar.heightPercent * 40) / 100}
          >
            <title>
              {formatLocalTimestamp(bar.startUnixNano)}:{' '}
              {formatCount(bar.count)}
            </title>
          </rect>
        ))}
      </svg>
    </figure>
  );
}
