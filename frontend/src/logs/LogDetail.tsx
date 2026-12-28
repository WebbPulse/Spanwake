/**
 * The expanded view of one log record.
 *
 * @packageDocumentation
 */

import type { LogEntry } from '../api/schemas';
import { formatUtcTimestamp, nanosToMillis } from '../format';
import { RouteLink } from '../navigation/RouteLink';
import type { ConsoleRoute } from '../navigation/route';
import { AttributeTable } from '../ui/Status';

/** Props for {@link LogDetail}. */
export interface LogDetailProps {
  /** The record. */
  readonly entry: LogEntry;
  /** Pushes a route; the trace link is left out when null. */
  readonly navigate: ((route: ConsoleRoute) => void) | null;
}

/**
 * Shows one record's attributes, resource and trace link.
 *
 * @param props - The record and the navigator.
 * @returns The detail panel.
 */
export function LogDetail({ entry, navigate }: LogDetailProps) {
  return (
    <div className="sw-log__detail">
      <pre className="sw-log__message">{entry.body}</pre>
      <dl className="sw-facts">
        <dt>Time (UTC)</dt>
        <dd data-testid="log-utc-time">
          {formatUtcTimestamp(entry.timestampUnixNano)}
        </dd>
        {entry.environment !== '' && (
          <>
            <dt>Environment</dt>
            <dd>{entry.environment}</dd>
          </>
        )}
        {entry.scopeName !== '' && (
          <>
            <dt>Scope</dt>
            <dd>{entry.scopeName}</dd>
          </>
        )}
        {entry.traceId !== '' && navigate !== null && (
          <>
            <dt>Trace</dt>
            <dd>
              <RouteLink
                navigate={navigate}
                to={{
                  view: 'trace',
                  traceId: entry.traceId,
                  spanId: entry.spanId === '' ? null : entry.spanId,
                  aroundMs: nanosToMillis(entry.timestampUnixNano),
                  from: null,
                }}
              >
                Open trace {entry.traceId}
              </RouteLink>
            </dd>
          </>
        )}
      </dl>
      <AttributeTable caption="Attributes" attributes={entry.attributes} />
      <AttributeTable caption="Resource" attributes={entry.resource} />
    </div>
  );
}
