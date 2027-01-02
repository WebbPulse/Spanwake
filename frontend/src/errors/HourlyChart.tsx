/**
 * An error group's events per hour, drawn by the chart log search uses.
 *
 * @packageDocumentation
 */

import { useMemo } from 'react';
import { useAsyncResult, type AsyncTask } from '../api/hooks';
import { Histogram } from '../logs/Histogram';
import { BUCKET_MS, layoutHistogram } from '../logs/volume';
import { RequestError } from '../ui/RequestError';
import { Loading } from '../ui/Status';
import { useErrorGroupsClient } from './context';
import { toUnixNano } from './labels';
import type { HourlyCount } from './schemas';

/** The hours the chart covers. */
export const CHART_HOURS = 24;

/** Props for {@link HourlyChart}. */
export interface HourlyChartProps {
  /** The org the group belongs to. */
  readonly orgId: string;
  /** The group. */
  readonly groupId: string;
}

/**
 * Reads and draws a group's events per hour over the last day.
 *
 * @param props - The org and the group.
 * @returns The chart, or its loading, failed or empty state.
 */
export function HourlyChart({ orgId, groupId }: HourlyChartProps) {
  const client = useErrorGroupsClient();
  const task = useMemo<AsyncTask<readonly HourlyCount[]>>(
    () => (signal) => client.readHourly(orgId, groupId, CHART_HOURS, signal),
    [client, orgId, groupId]
  );
  const hourly = useAsyncResult(task);
  switch (hourly.status) {
    case 'idle':
    case 'loading':
      return <Loading label="Loading events per hour" />;
    case 'error':
      return <RequestError failure={hourly.failure} onRetry={hourly.retry} />;
    case 'ready':
      return <Chart hours={hourly.value} />;
  }
}

/** Props for {@link Chart}. */
interface ChartProps {
  /** The counts, oldest first. */
  readonly hours: readonly HourlyCount[];
}

/**
 * Draws hourly counts, or says there were no events.
 *
 * @param props - The counts.
 * @returns The chart.
 */
function Chart({ hours }: ChartProps) {
  const period = `in the last ${String(CHART_HOURS)} hours`;
  const total = hours.reduce((sum, hour) => sum + hour.count, 0);
  const first = hours[0];
  const last = hours.at(-1);
  if (first === undefined || last === undefined || total === 0) {
    return <p className="sw-muted">No events {period}.</p>;
  }
  const range = {
    start: new Date(first.hour).toISOString(),
    end: new Date(Date.parse(last.hour) + BUCKET_MS['1h']).toISOString(),
  };
  const bars = layoutHistogram(
    hours.map((hour) => ({
      bucketStartUnixNano: toUnixNano(hour.hour),
      count: hour.count,
      severity: 'ERROR',
    })),
    range,
    '1h'
  );
  return (
    <Histogram
      bars={bars}
      total={total}
      range={range}
      noun="event"
      period={period}
      bySeverity={false}
    />
  );
}
