/**
 * A small bar per hour of an error group's last day, read once its row is on
 * screen because the API answers one group at a time.
 *
 * @packageDocumentation
 */

import { useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { useAsyncResult, type AsyncTask } from '../api/hooks';
import { useErrorGroupsClient } from './context';
import { countOf } from './labels';
import type { HourlyCount } from './schemas';

/** The hours a sparkline covers. */
export const SPARKLINE_HOURS = 24;

/** The drawing's height in its own units; each hour is one unit wide. */
const VIEW_HEIGHT = 10;

/** The shortest bar drawn for an hour with any events. */
const MIN_BAR = 1;

/**
 * Tells whether an element has come into view, and stays true afterwards. A
 * browser that cannot tell counts it as in view.
 *
 * @returns The ref to put on the element, and whether it has been in view.
 */
function useSeen(): readonly [RefObject<HTMLSpanElement | null>, boolean] {
  const ref = useRef<HTMLSpanElement | null>(null);
  const [seen, setSeen] = useState(
    () => typeof IntersectionObserver === 'undefined'
  );
  useEffect(() => {
    const element = ref.current;
    if (seen || element === null) {
      return undefined;
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setSeen(true);
      }
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, [seen]);
  return [ref, seen];
}

/** Props for {@link Sparkline}. */
export interface SparklineProps {
  /** The org the group belongs to. */
  readonly orgId: string;
  /** The group. */
  readonly groupId: string;
}

/**
 * Draws a group's events per hour over the last day. Its space is reserved
 * while the counts load.
 *
 * @param props - The org and the group.
 * @returns The sparkline.
 */
export function Sparkline({ orgId, groupId }: SparklineProps) {
  const client = useErrorGroupsClient();
  const [ref, seen] = useSeen();
  const task = useMemo<AsyncTask<readonly HourlyCount[]> | null>(
    () =>
      seen
        ? (signal) => client.readHourly(orgId, groupId, SPARKLINE_HOURS, signal)
        : null,
    [client, orgId, groupId, seen]
  );
  const hourly = useAsyncResult(task);
  return (
    <span ref={ref} className="sw-sparkline">
      {hourly.status === 'ready' && <Bars hours={hourly.value} />}
      {hourly.status === 'error' && (
        <span className="sw-muted">No hourly counts</span>
      )}
    </span>
  );
}

/** Props for {@link Bars}. */
interface BarsProps {
  /** The counts, oldest first. */
  readonly hours: readonly HourlyCount[];
}

/**
 * Draws one bar per hour, scaled to the busiest one.
 *
 * @param props - The counts.
 * @returns The drawing.
 */
function Bars({ hours }: BarsProps) {
  const busiest = Math.max(1, ...hours.map((hour) => hour.count));
  const total = hours.reduce((sum, hour) => sum + hour.count, 0);
  return (
    <svg
      role="img"
      aria-label={`${countOf(total, 'event')} in the last ${String(hours.length)} hours`}
      viewBox={`0 0 ${String(Math.max(1, hours.length))} ${String(VIEW_HEIGHT)}`}
      preserveAspectRatio="none"
    >
      {hours.map((hour, index) => {
        const height =
          hour.count === 0
            ? 0
            : Math.max(MIN_BAR, (hour.count / busiest) * VIEW_HEIGHT);
        return (
          <rect
            key={hour.hour}
            x={index + 0.1}
            y={VIEW_HEIGHT - height}
            width={0.8}
            height={height}
          />
        );
      })}
    </svg>
  );
}
