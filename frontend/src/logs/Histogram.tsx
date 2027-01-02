/**
 * The histogram of log or event volume over a range of time.
 *
 * @packageDocumentation
 */

import { useId, useState, type KeyboardEvent, type PointerEvent } from 'react';
import type { TimeRangeBody } from '../api/client';
import { formatCount, nanosToMillis } from '../format';
import {
  axisTicks,
  describeBar,
  STACK_BANDS,
  type HistogramBar,
  type StackBand,
} from './volume';

/** The smallest drag, as a percentage of the width, that narrows the range. */
const MIN_BRUSH_PERCENT = 1;

/** The chart's drawing height in view box units. */
const HEIGHT = 40;

/** Props for {@link Histogram}. */
export interface HistogramProps {
  /** The bars to draw. */
  readonly bars: readonly HistogramBar[];
  /** The total the bars add up to. */
  readonly total: number;
  /** The range the bars cover. */
  readonly range: TimeRangeBody;
  /**
   * Narrows the search to a dragged range, in milliseconds since the epoch.
   * Without it the chart can be read but not zoomed.
   */
  readonly onBrush?: (startMs: number, endMs: number) => void;
  /** What the bars count, in the singular; `log` when left out. */
  readonly noun?: string;
  /** The range in words; `over the selected range` when left out. */
  readonly period?: string;
  /** Whether to name the severities drawn; true when left out. */
  readonly bySeverity?: boolean;
}

/** A drag in progress, as percentages of the width. */
interface Brush {
  /** Where the drag started. */
  readonly from: number;
  /** Where the pointer is now. */
  readonly to: number;
}

/**
 * Names a band for its CSS class.
 *
 * @param band - The band.
 * @returns The modifier, such as `error`.
 */
function bandClass(band: StackBand): string {
  return band.toLowerCase();
}

/**
 * Finds the bar under a horizontal position.
 *
 * @param bars - The bars.
 * @param percent - The position across the width, 0 to 100.
 * @returns The bar's index, or null when no bar is there.
 */
function barAt(bars: readonly HistogramBar[], percent: number): number | null {
  const index = bars.findIndex(
    (bar) =>
      percent >= bar.xPercent && percent <= bar.xPercent + bar.widthPercent
  );
  return index === -1 ? null : index;
}

/**
 * Draws volume over a range as bars stacked by severity, with a time axis.
 * Hovering or moving with the arrow keys reads a bucket out. With a brush
 * handler, dragging across the chart narrows the search to that span, and
 * Enter narrows it to the bucket being read.
 *
 * @param props - The bars, their total and range, the words for them and the
 *   brush handler.
 * @returns The chart figure, or null when there are no bars to draw.
 */
export function Histogram({
  bars,
  total,
  range,
  onBrush,
  noun = 'log',
  period = 'over the selected range',
  bySeverity = true,
}: HistogramProps) {
  const readoutId = useId();
  const [active, setActive] = useState<number | null>(null);
  const [brush, setBrush] = useState<Brush | null>(null);
  const ticks = axisTicks(range);
  const bands = STACK_BANDS.filter((band) =>
    bars.some((bar) => bar.segments.some((segment) => segment.band === band))
  );
  const activeBar = active === null ? undefined : bars[active];

  if (bands.length === 0) {
    return null;
  }

  /**
   * Converts a pointer position to a percentage of the plot's width.
   *
   * @param event - The pointer event.
   * @returns The position, clamped to 0 to 100.
   */
  function percentOf(event: PointerEvent<HTMLDivElement>): number {
    const box = event.currentTarget.getBoundingClientRect();
    if (box.width <= 0) {
      return 0;
    }
    return Math.min(
      100,
      Math.max(0, ((event.clientX - box.left) / box.width) * 100)
    );
  }

  /**
   * Starts a drag.
   *
   * @param event - The pointer press.
   */
  function onPointerDown(event: PointerEvent<HTMLDivElement>): void {
    if (onBrush === undefined) {
      return;
    }
    const at = percentOf(event);
    event.currentTarget.setPointerCapture(event.pointerId);
    setBrush({ from: at, to: at });
  }

  /**
   * Follows the pointer, reading out the bar under it and extending a drag.
   *
   * @param event - The pointer move.
   */
  function onPointerMove(event: PointerEvent<HTMLDivElement>): void {
    const at = percentOf(event);
    setActive(barAt(bars, at));
    setBrush((current) => (current === null ? null : { ...current, to: at }));
  }

  /**
   * Ends a drag, narrowing the search when it spans enough of the chart.
   *
   * @param event - The pointer release.
   */
  function onPointerUp(event: PointerEvent<HTMLDivElement>): void {
    if (onBrush === undefined) {
      return;
    }
    const at = percentOf(event);
    const from = brush?.from ?? at;
    setBrush(null);
    const low = Math.min(from, at);
    const high = Math.max(from, at);
    if (high - low < MIN_BRUSH_PERCENT) {
      return;
    }
    const startMs = Date.parse(range.start);
    const spanMs = Date.parse(range.end) - startMs;
    onBrush(
      Math.round(startMs + (low / 100) * spanMs),
      Math.round(startMs + (high / 100) * spanMs)
    );
  }

  /**
   * Moves the read-out bar with the arrow, Home and End keys, and narrows the
   * search to that bar on Enter.
   *
   * @param event - The key press.
   */
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>): void {
    const last = bars.length - 1;
    const moves: Readonly<Record<string, number>> = {
      ArrowLeft: Math.max(0, (active ?? 1) - 1),
      ArrowRight: Math.min(last, (active ?? -1) + 1),
      Home: 0,
      End: last,
    };
    const next = moves[event.key];
    if (next !== undefined) {
      event.preventDefault();
      setActive(next);
    } else if (
      event.key === 'Enter' &&
      activeBar !== undefined &&
      onBrush !== undefined
    ) {
      event.preventDefault();
      onBrush(
        Math.round(nanosToMillis(activeBar.startUnixNano)),
        Math.round(nanosToMillis(activeBar.endUnixNano))
      );
    } else if (event.key === 'Escape') {
      setActive(null);
    }
  }

  const brushLow = brush === null ? 0 : Math.min(brush.from, brush.to);
  const brushWidth = brush === null ? 0 : Math.abs(brush.to - brush.from);

  return (
    <figure className="sw-histogram">
      <div
        className={
          onBrush === undefined
            ? 'sw-histogram__plot'
            : 'sw-histogram__plot sw-histogram__plot--zoom'
        }
        role="group"
        tabIndex={0}
        aria-label={`${formatCount(total)} ${noun}${total === 1 ? '' : 's'} ${period}. Use the arrow keys to read each bucket${onBrush === undefined ? '' : ' and Enter to zoom in on it'}.`}
        aria-describedby={readoutId}
        data-testid="histogram-plot"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={() => {
          if (brush === null) {
            setActive(null);
          }
        }}
        onKeyDown={onKeyDown}
        onBlur={() => {
          setActive(null);
        }}
      >
        <svg
          viewBox={`0 0 100 ${String(HEIGHT)}`}
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          {bars.map((bar, index) => {
            const x = bar.xPercent;
            const width = Math.max(bar.widthPercent - 0.15, 0.2);
            return (
              <g
                key={bar.startUnixNano}
                className={
                  index === active
                    ? 'sw-histogram__bar sw-histogram__bar--active'
                    : 'sw-histogram__bar'
                }
              >
                {bar.segments.map((segment) => (
                  <rect
                    key={segment.band}
                    className={`sw-histogram__seg sw-histogram__seg--${bandClass(segment.band)}`}
                    x={x}
                    width={width}
                    y={
                      HEIGHT -
                      ((segment.offsetPercent + segment.heightPercent) *
                        HEIGHT) /
                        100
                    }
                    height={(segment.heightPercent * HEIGHT) / 100}
                  />
                ))}
              </g>
            );
          })}
          {brush !== null && brushWidth > 0 && (
            <rect
              className="sw-histogram__brush"
              data-testid="histogram-brush"
              x={brushLow}
              width={brushWidth}
              y={0}
              height={HEIGHT}
            />
          )}
        </svg>
      </div>
      <div className="sw-histogram__axis" aria-hidden="true">
        {ticks.map((tick) => (
          <span
            key={tick.xPercent}
            className="sw-histogram__tick"
            style={{ left: `min(${String(tick.xPercent)}%, 100% - 1rem)` }}
          >
            {tick.label}
          </span>
        ))}
      </div>
      <figcaption className="sw-histogram__caption">
        <span
          id={readoutId}
          className="sw-histogram__readout"
          data-testid="histogram-readout"
          aria-live="polite"
        >
          {activeBar !== undefined
            ? describeBar(activeBar, noun, bySeverity)
            : `Point at a bar or use the arrow keys to read it.${onBrush === undefined ? '' : ' Drag across the chart, or press Enter on a bar, to zoom in.'}`}
        </span>
        {bySeverity && (
          <ul className="sw-histogram__legend" aria-label="Severities">
            {bands.map((band) => (
              <li key={band}>
                <span
                  className={`sw-histogram__swatch sw-histogram__seg--${bandClass(band)}`}
                  aria-hidden="true"
                />
                {band}
              </li>
            ))}
          </ul>
        )}
      </figcaption>
    </figure>
  );
}
