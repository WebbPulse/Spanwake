/**
 * The trace page: a waterfall of every span, the selected span's details and
 * the trace's logs inline.
 *
 * @packageDocumentation
 */

import { useMemo, useState } from 'react';
import { readAllPages } from '../api/client';
import {
  useAsyncResult,
  useQueryClient,
  type AsyncState,
  type AsyncTask,
} from '../api/hooks';
import type { LogEntry, SpanEntry } from '../api/schemas';
import { formatCount, formatDuration } from '../format';
import { Timestamp } from '../ui/Timestamp';
import { LogDetail } from '../logs/LogDetail';
import { DEFAULT_LOG_SEARCH, SEARCH_LIMIT } from '../logs/filters';
import type { TraceSearchState } from './filters';
import { RouteLink } from '../navigation/RouteLink';
import type { ConsoleRoute } from '../navigation/route';
import { moveRowFocus } from '../ui/keyboard';
import { asyncSource } from '../ui/loadSource';
import { LoadView } from '../ui/LoadView';
import { AttributeTable } from '../ui/Status';
import {
  findSpan,
  linkedLogSearch,
  logCountsBySpan,
  logsOfTrace,
  traceLookupBody,
} from './linkedLogs';
import { layoutWaterfall, type WaterfallLayout } from './waterfall';

/** What the search for a trace's logs found. */
interface TraceLogs {
  /** The records that carry the trace's id, oldest first. */
  readonly records: readonly LogEntry[];
  /** Whether the search returned as many rows as it may, so some may be missing. */
  readonly capped: boolean;
}

/** The records to count while the logs load. */
const NO_LOGS: readonly LogEntry[] = [];

/** Props for {@link TracePage}. */
export interface TracePageProps {
  /** The trace to show. */
  readonly traceId: string;
  /** The selected span, or null. */
  readonly spanId: string | null;
  /** An instant inside the trace, in Unix ms, or null for the default lookback. */
  readonly aroundMs: number | null;
  /** The trace search to go back to, or null to go back to the logs. */
  readonly from: TraceSearchState | null;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Shows one trace as a waterfall with its logs.
 *
 * @param props - The trace, selection, the search it came from and navigator.
 * @returns The page.
 */
export function TracePage({
  traceId,
  spanId,
  aroundMs,
  from,
  navigate,
}: TracePageProps) {
  const client = useQueryClient();

  const traceTask = useMemo<AsyncTask<readonly SpanEntry[]>>(
    () => async (signal) => {
      const accepted = await client.startTrace(
        traceLookupBody(traceId, aroundMs),
        signal
      );
      await client.waitForQuery(accepted.queryId, signal);
      return readAllPages(
        (token, pageSignal) =>
          client.readTracePage(accepted.queryId, token, 1000, pageSignal),
        signal
      );
    },
    [client, traceId, aroundMs]
  );
  const trace = useAsyncResult(traceTask);
  const spans = trace.status === 'ready' ? trace.value : null;
  const layout = useMemo(
    () => (spans === null ? null : layoutWaterfall(spans)),
    [spans]
  );

  const logsTask = useMemo<AsyncTask<TraceLogs> | null>(() => {
    const body = layout === null ? null : linkedLogSearch(layout);
    if (body === null) {
      return null;
    }
    return async (signal) => {
      const accepted = await client.startLogSearch(body, signal);
      await client.waitForQuery(accepted.queryId, signal);
      const found = await readAllPages(
        (token, pageSignal) =>
          client.readLogPage(accepted.queryId, token, 1000, pageSignal),
        signal
      );
      return {
        records: logsOfTrace(found, traceId),
        capped: found.length >= SEARCH_LIMIT,
      };
    };
  }, [client, layout, traceId]);
  const logs = useAsyncResult(logsTask);

  /**
   * Selects a span by putting it in the URL.
   *
   * @param next - The span id, or null to clear the selection.
   */
  function select(next: string | null): void {
    navigate({ view: 'trace', traceId, spanId: next, aroundMs, from });
  }

  return (
    <section
      className="sw-page"
      aria-labelledby="trace-heading"
      data-testid="page-trace"
    >
      <header className="sw-page__header">
        <RouteLink
          navigate={navigate}
          to={
            from === null
              ? { view: 'logs', search: DEFAULT_LOG_SEARCH }
              : { view: 'traces', search: from }
          }
        >
          {from === null ? '← Logs' : '← Traces'}
        </RouteLink>
        <h2 id="trace-heading">
          Trace <code>{traceId}</code>
        </h2>
        {layout !== null && layout.rows.length > 0 && (
          <p className="sw-muted" data-testid="trace-summary">
            {formatCount(layout.rows.length)}{' '}
            {layout.rows.length === 1 ? 'span' : 'spans'} ·{' '}
            {formatCount(layout.services.length)}{' '}
            {layout.services.length === 1 ? 'service' : 'services'} ·{' '}
            {formatDuration(layout.durationNs)} · started{' '}
            <Timestamp unixNano={layout.startUnixNano} />
          </p>
        )}
      </header>
      <LoadView
        source={asyncSource(trace, () => layout)}
        label="Loading trace"
        isEmpty={(loaded) => loaded === null || loaded.rows.length === 0}
        empty={
          <p className="sw-empty">
            No spans were found for this trace in the searched window. Spans can
            take a few minutes to become searchable.
          </p>
        }
      >
        {(loaded) =>
          loaded !== null && (
            <TraceBodyView
              layout={loaded}
              spanId={spanId}
              logs={logs}
              onSelect={select}
            />
          )
        }
      </LoadView>
    </section>
  );
}

/** Props for {@link TraceBodyView}. */
interface TraceBodyViewProps {
  /** The laid-out trace. */
  readonly layout: WaterfallLayout;
  /** The selected span, or null. */
  readonly spanId: string | null;
  /** The read of the trace's logs. */
  readonly logs: AsyncState<TraceLogs>;
  /** Selects a span. */
  readonly onSelect: (spanId: string | null) => void;
}

/**
 * Lays out the waterfall, the selected span and the trace's logs.
 *
 * @param props - The layout, selection and logs.
 * @returns The trace body.
 */
function TraceBodyView({ layout, spanId, logs, onSelect }: TraceBodyViewProps) {
  const records = logs.status === 'ready' ? logs.value.records : NO_LOGS;
  const counts = useMemo(() => logCountsBySpan(records), [records]);
  const selected = findSpan(
    layout.rows.map((row) => row.span),
    spanId
  );
  return (
    <div className="sw-trace">
      <ol className="sw-waterfall" aria-label="Spans" onKeyDown={moveRowFocus}>
        {layout.rows.map((row) => {
          const isSelected = row.span.spanId === spanId;
          const logCount = counts.get(row.span.spanId) ?? 0;
          return (
            <li key={row.span.spanId} className="sw-waterfall__item">
              <button
                type="button"
                data-nav-row=""
                className={`sw-span${row.span.status === 'error' ? ' sw-span--error' : ''}`}
                aria-pressed={isSelected}
                onClick={() => {
                  onSelect(isSelected ? null : row.span.spanId);
                }}
              >
                <span
                  className="sw-span__label"
                  style={{ paddingLeft: `${row.depth * 0.9}rem` }}
                >
                  <span className="sw-span__service">{row.span.service}</span>{' '}
                  <span className="sw-span__name">{row.span.name}</span>
                  {row.orphan && <span className="sw-tag">parent missing</span>}
                  {logCount > 0 && (
                    <span className="sw-tag" data-testid="span-log-count">
                      {formatCount(logCount)} {logCount === 1 ? 'log' : 'logs'}
                    </span>
                  )}
                </span>
                <span className="sw-span__track" aria-hidden="true">
                  <span
                    className="sw-span__bar"
                    style={{
                      left: `${row.offsetPercent}%`,
                      width: `${row.widthPercent}%`,
                    }}
                  />
                </span>
                <span className="sw-span__duration">
                  {formatDuration(row.span.durationNs)}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
      {selected !== null && (
        <SpanDetail
          span={selected}
          startUnixNano={layout.startUnixNano}
          logs={logs}
        />
      )}
      <section className="sw-trace__logs" aria-labelledby="trace-logs-heading">
        <h3 id="trace-logs-heading">Logs in this trace</h3>
        <LoadView
          source={asyncSource(logs, (value) => value)}
          label="Loading trace logs"
          isEmpty={(value) => value.records.length === 0 && !value.capped}
          empty={<p className="sw-empty">No logs carry this trace id.</p>}
        >
          {({ records, capped }) => (
            <>
              {capped && (
                <p className="sw-muted">
                  Only the newest {formatCount(SEARCH_LIMIT)} logs from this
                  trace’s services and time were searched. More of its logs may
                  exist.
                </p>
              )}
              {records.length > 0 && (
                <TraceLogList logs={records} label="Trace logs" />
              )}
            </>
          )}
        </LoadView>
      </section>
    </div>
  );
}

/** Props for {@link SpanDetail}. */
interface SpanDetailProps {
  /** The span. */
  readonly span: SpanEntry;
  /** The trace's start, for the span's offset. */
  readonly startUnixNano: number;
  /** The read of the trace's logs. */
  readonly logs: AsyncState<TraceLogs>;
}

/**
 * Shows one span's timing, status, attributes, events, links and logs.
 *
 * @param props - The span, trace start and logs.
 * @returns The detail panel.
 */
function SpanDetail({ span, startUnixNano, logs }: SpanDetailProps) {
  return (
    <aside
      className="sw-span-detail"
      aria-label={`Span ${span.name}`}
      data-testid="span-detail"
    >
      <h3>{span.name}</h3>
      <dl className="sw-facts">
        <dt>Service</dt>
        <dd>{span.service}</dd>
        <dt>Kind</dt>
        <dd>{span.kind}</dd>
        <dt>Status</dt>
        <dd>
          {span.status}
          {span.statusMessage !== '' && <>: {span.statusMessage}</>}
        </dd>
        <dt>Duration</dt>
        <dd>{formatDuration(span.durationNs)}</dd>
        <dt>Starts at</dt>
        <dd>+{formatDuration(span.timestampUnixNano - startUnixNano)}</dd>
        <dt>Span id</dt>
        <dd>
          <code>{span.spanId}</code>
        </dd>
      </dl>
      <AttributeTable caption="Attributes" attributes={span.attributes} />
      <AttributeTable caption="Resource" attributes={span.resource} />
      {span.events.length > 0 && (
        <section>
          <h4>Events</h4>
          <ol className="sw-events">
            {span.events.map((event, index) => (
              <li key={`${event.timestampUnixNano}:${index}`}>
                <strong>{event.name}</strong> at +
                {formatDuration(
                  event.timestampUnixNano - span.timestampUnixNano
                )}
                <AttributeTable
                  caption={`${event.name} attributes`}
                  attributes={event.attributes}
                />
              </li>
            ))}
          </ol>
        </section>
      )}
      {span.links.length > 0 && (
        <section>
          <h4>Links</h4>
          <ul>
            {span.links.map((link) => (
              <li key={`${link.traceId}:${link.spanId}`}>
                <code>
                  {link.traceId}/{link.spanId}
                </code>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section>
        <h4>Span logs</h4>
        <LoadView
          source={asyncSource(logs, ({ records }) =>
            records.filter((entry) => entry.spanId === span.spanId)
          )}
          label="Loading span logs"
          empty={
            <p className="sw-empty">No logs were recorded on this span.</p>
          }
        >
          {(spanLogs) => <TraceLogList logs={spanLogs} label="Span logs" />}
        </LoadView>
      </section>
    </aside>
  );
}

/** Props for {@link TraceLogList}. */
interface TraceLogListProps {
  /** The records, oldest first. */
  readonly logs: readonly LogEntry[];
  /** The accessible name of the list. */
  readonly label: string;
}

/**
 * Lists a trace's records, each expandable to its detail.
 *
 * @param props - The records and the list's name.
 * @returns The list.
 */
function TraceLogList({ logs, label }: TraceLogListProps) {
  const [open, setOpen] = useState<number | null>(null);
  return (
    <ol className="sw-logs" aria-label={label} onKeyDown={moveRowFocus}>
      {logs.map((entry, index) => (
        <li key={`${entry.timestampUnixNano}:${index}`} className="sw-log">
          <button
            type="button"
            data-nav-row=""
            className="sw-log__row"
            aria-expanded={open === index}
            onClick={() => {
              setOpen(open === index ? null : index);
            }}
          >
            <Timestamp
              className="sw-log__time"
              unixNano={entry.timestampUnixNano}
            />
            <span className={`sw-sev sw-sev--${entry.severity.toLowerCase()}`}>
              {entry.severity}
            </span>
            <span className="sw-log__service">{entry.service}</span>
            <span className="sw-log__body">{entry.body}</span>
          </button>
          {open === index && <LogDetail entry={entry} navigate={null} />}
        </li>
      ))}
    </ol>
  );
}
