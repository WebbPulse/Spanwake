/**
 * One error group's page: its status, events per hour, latest event and where
 * its events came from. Titles, messages, frames and tags come from the tenant
 * and are shown as text only.
 *
 * @packageDocumentation
 */

import { Fragment, useMemo, useState } from 'react';
import { useAsyncResult, type AsyncTask } from '../api/hooks';
import { formatCount, formatUtcTimestamp } from '../format';
import { RouteLink } from '../navigation/RouteLink';
import { eventTraceRoute, type ConsoleRoute } from '../navigation/route';
import { RequestError } from '../ui/RequestError';
import { AttributeTable, Loading } from '../ui/Status';
import { Timestamp } from '../ui/Timestamp';
import { useErrorGroupsClient } from './context';
import type { ErrorSearchState } from './filters';
import { HourlyChart } from './HourlyChart';
import { countOf, toUnixNano } from './labels';
import type {
  Breakdown,
  ErrorEvent,
  ErrorGroup,
  ErrorGroupDetail,
} from './schemas';
import { StackTrace } from './StackTrace';
import { StatusControls } from './StatusControls';

/** Props for {@link ErrorGroupPage}. */
export interface ErrorGroupPageProps {
  /** The org the group belongs to. */
  readonly orgId: string;
  /** The group. */
  readonly groupId: string;
  /** The search to go back to. */
  readonly from: ErrorSearchState;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Reads and shows one error group.
 *
 * @param props - The org, the group, the search it was opened from and the
 *   navigator.
 * @returns The page.
 */
export function ErrorGroupPage({
  orgId,
  groupId,
  from,
  navigate,
}: ErrorGroupPageProps) {
  const client = useErrorGroupsClient();
  const task = useMemo<AsyncTask<ErrorGroupDetail>>(
    () => (signal) => client.readGroup(orgId, groupId, signal),
    [client, orgId, groupId]
  );
  const detail = useAsyncResult(task);
  return (
    <section
      className="sw-page"
      aria-labelledby="error-heading"
      data-testid="page-error"
    >
      <RouteLink navigate={navigate} to={{ view: 'errors', search: from }}>
        ← Errors
      </RouteLink>
      {detail.status === 'ready' ? (
        <GroupDetail orgId={orgId} detail={detail.value} navigate={navigate} />
      ) : (
        <>
          <header className="sw-page__header">
            <h2 id="error-heading">Error</h2>
          </header>
          {detail.status === 'error' ? (
            <RequestError failure={detail.failure} onRetry={detail.retry} />
          ) : (
            <Loading label="Loading error" />
          )}
        </>
      )}
    </section>
  );
}

/** Props for {@link GroupDetail}. */
interface GroupDetailProps {
  /** The org the group belongs to. */
  readonly orgId: string;
  /** The group as read. */
  readonly detail: ErrorGroupDetail;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Shows a group that was read, and keeps it current as its status changes.
 *
 * @param props - The org, the group and the navigator.
 * @returns The group's sections.
 */
function GroupDetail({ orgId, detail, navigate }: GroupDetailProps) {
  const [changed, setChanged] = useState<ErrorGroup | null>(null);
  const group = changed ?? detail;
  return (
    <div className="sw-error-group">
      <header>
        <h2 id="error-heading">{group.title}</h2>
        {group.culprit !== '' && (
          <p className="sw-muted">
            <code>{group.culprit}</code>
          </p>
        )}
        <p className="sw-muted" data-testid="error-summary">
          {countOf(group.eventCount, 'event')} · first seen{' '}
          <Timestamp unixNano={toUnixNano(group.firstSeen)} /> · last seen{' '}
          <Timestamp unixNano={toUnixNano(group.lastSeen)} />
        </p>
      </header>
      <StatusControls orgId={orgId} group={group} onChanged={setChanged} />
      <section aria-labelledby="error-hours">
        <h3 id="error-hours">Events per hour</h3>
        <HourlyChart orgId={orgId} groupId={group.groupId} />
      </section>
      <LatestEvent event={detail.sample} navigate={navigate} />
      <section className="sw-breakdowns" aria-label="Where it happens">
        <BreakdownTable caption="Releases" breakdown={detail.releases} />
        <BreakdownTable
          caption="Environments"
          breakdown={detail.environmentCounts}
        />
      </section>
    </div>
  );
}

/** Props for {@link LatestEvent}. */
interface LatestEventProps {
  /** The event. */
  readonly event: ErrorEvent;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Shows a group's latest event: its message, stack trace, facts and tags. The
 * trace is linked only when its id is well formed.
 *
 * @param props - The event and the navigator.
 * @returns The section.
 */
function LatestEvent({ event, navigate }: LatestEventProps) {
  const trace = eventTraceRoute(
    event.traceId,
    event.spanId,
    Date.parse(event.timestamp)
  );
  const facts = [
    ['Service', event.service],
    ['Environment', event.environment],
    ['Release', event.release],
  ] as const;
  return (
    <section aria-labelledby="error-latest">
      <h3 id="error-latest">Latest event</h3>
      <p className="sw-error-group__message" data-testid="error-message">
        {event.message}
      </p>
      <StackTrace event={event} />
      <dl className="sw-facts">
        <dt>Time (UTC)</dt>
        <dd data-testid="error-utc-time">
          {formatUtcTimestamp(toUnixNano(event.timestamp))}
        </dd>
        {facts.map(
          ([name, value]) =>
            value !== '' && (
              <Fragment key={name}>
                <dt>{name}</dt>
                <dd>{value}</dd>
              </Fragment>
            )
        )}
        {trace !== null && (
          <>
            <dt>Trace</dt>
            <dd>
              <RouteLink navigate={navigate} to={trace}>
                Open trace {event.traceId}
              </RouteLink>
            </dd>
          </>
        )}
      </dl>
      <AttributeTable caption="Tags" attributes={event.tags} />
    </section>
  );
}

/** Props for {@link BreakdownTable}. */
interface BreakdownTableProps {
  /** What the values are. */
  readonly caption: string;
  /** The values and their events. */
  readonly breakdown: Breakdown;
}

/**
 * Lists the events per value of one property, most first, with the rest
 * counted together.
 *
 * @param props - The caption and the breakdown.
 * @returns The table, or null when no event names a value.
 */
function BreakdownTable({ caption, breakdown }: BreakdownTableProps) {
  const { values, other } = breakdown;
  if (values.length === 0 && other === 0) {
    return null;
  }
  return (
    <table className="sw-attrs">
      <caption>{caption}</caption>
      <tbody>
        {[...values]
          .sort((left, right) => right.count - left.count)
          .map(({ value, count }) => (
            <tr key={value}>
              <th scope="row">{value === '' ? 'Not set' : value}</th>
              <td>{formatCount(count)}</td>
            </tr>
          ))}
        {other > 0 && (
          <tr>
            <th scope="row">All others</th>
            <td>{formatCount(other)}</td>
          </tr>
        )}
      </tbody>
    </table>
  );
}
