/**
 * The log search page: filters, a volume histogram with the real total, and
 * paged results that open their trace.
 *
 * @packageDocumentation
 */

import { useMemo, useState } from 'react';
import { readAllPages } from '../api/client';
import {
  useAsyncResult,
  usePagedQuery,
  useQueryClient,
  type AsyncTask,
  type PagedSource,
} from '../api/hooks';
import type { HistogramBucket, LogEntry } from '../api/schemas';
import { formatCount } from '../format';
import { Timestamp } from '../ui/Timestamp';
import { routeHref, type ConsoleRoute } from '../navigation/route';
import { moveRowFocus } from '../ui/keyboard';
import { RequestError } from '../ui/RequestError';
import { Loading } from '../ui/Status';
import {
  histogramBucket,
  resolveTimeRange,
  SEARCH_LIMIT,
  toHistogramBody,
  toLogSearchBody,
  widenSearch,
  type LogSearchState,
} from './filters';
import { EmptySearch } from './EmptySearch';
import { Histogram } from './Histogram';
import { LogDetail } from './LogDetail';
import { useLogFacets } from './catalog';
import { SearchForm } from './SearchForm';
import { layoutHistogram } from './volume';

/** The rows read per results page. */
const LOG_PAGE_SIZE = 100;

/** Props for {@link LogSearchPage}. */
export interface LogSearchPageProps {
  /** The search the URL names. */
  readonly search: LogSearchState;
  /** The org whose catalog fills the pickers. */
  readonly orgId: string;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** The clock; injectable for tests. */
  readonly now?: () => Date;
}

/**
 * Builds a stable React key for a log record.
 *
 * @param entry - The record.
 * @param index - Its position in the results.
 * @returns The key.
 */
function logKey(entry: LogEntry, index: number): string {
  return `${entry.timestampUnixNano}:${entry.spanId}:${index}`;
}

/**
 * Reads the system clock.
 *
 * @returns The current time.
 */
const systemNow = (): Date => new Date();

/**
 * Searches logs over the URL's filters and time range.
 *
 * @param props - The search, org, navigator and clock.
 * @returns The page.
 */
export function LogSearchPage({
  search,
  orgId,
  navigate,
  now = systemNow,
}: LogSearchPageProps) {
  const client = useQueryClient();
  const range = useMemo(() => resolveTimeRange(search, now()), [search, now]);

  const histogramTask = useMemo<AsyncTask<readonly HistogramBucket[]>>(
    () => async (signal) => {
      const accepted = await client.startHistogram(
        toHistogramBody(search, range),
        signal
      );
      await client.waitForQuery(accepted.queryId, signal);
      return readAllPages(
        (token, pageSignal) =>
          client.readHistogramPage(accepted.queryId, token, 1000, pageSignal),
        signal
      );
    },
    [client, search, range]
  );

  const logSource = useMemo<PagedSource<LogEntry>>(
    () => ({
      async start(signal) {
        const accepted = await client.startLogSearch(
          toLogSearchBody(search, range),
          signal
        );
        await client.waitForQuery(accepted.queryId, signal);
        return accepted.queryId;
      },
      readPage: (queryId, token, signal) =>
        client.readLogPage(queryId, token, LOG_PAGE_SIZE, signal),
    }),
    [client, search, range]
  );

  const histogram = useAsyncResult(histogramTask);
  const facets = useLogFacets(orgId);
  const [logs, loadMore] = usePagedQuery(logSource);

  return (
    <section
      className="sw-page"
      aria-labelledby="logs-heading"
      data-testid="page-logs"
    >
      <header className="sw-page__header">
        <h2 id="logs-heading">Logs</h2>
        <p className="sw-muted">
          <Timestamp unixNano={Date.parse(range.start) * 1e6} /> to{' '}
          <Timestamp unixNano={Date.parse(range.end) * 1e6} />
        </p>
      </header>
      <SearchForm
        key={routeHref({ view: 'logs', search })}
        initial={search}
        facets={facets}
        orgId={orgId}
        navigate={navigate}
        onSearch={(next) => {
          navigate({
            view: 'logs',
            search:
              next.since === null
                ? { ...next, until: now().toISOString() }
                : next,
          });
        }}
      />
      <div
        className={
          histogram.status === 'ready'
            ? 'sw-volume'
            : 'sw-volume sw-volume--reserved'
        }
        data-testid="log-volume"
        aria-live="polite"
      >
        {histogram.status === 'loading' && (
          <Loading label="Loading log volume" />
        )}
        {histogram.status === 'error' && (
          <RequestError failure={histogram.failure} onRetry={histogram.retry} />
        )}
        {histogram.status === 'ready' && (
          <VolumeSummary
            buckets={histogram.value}
            search={search}
            range={range}
            shown={logs.status === 'ready' ? logs.items.length : null}
            onBrush={(startMs, endMs) => {
              navigate({
                view: 'logs',
                search: {
                  ...search,
                  since: new Date(startMs).toISOString(),
                  until: new Date(endMs).toISOString(),
                },
              });
            }}
          />
        )}
      </div>
      {logs.status === 'loading' && <Loading label="Loading logs" />}
      {logs.status === 'error' && (
        <RequestError failure={logs.failure} onRetry={logs.retry} />
      )}
      {logs.status === 'ready' && (
        <>
          {logs.items.length === 0 ? (
            <EmptySearch
              message="No logs match this search."
              suggestion={widenSearch(search)}
              onSearch={(next) => {
                navigate({ view: 'logs', search: next });
              }}
            />
          ) : (
            <LogResults items={logs.items} navigate={navigate} />
          )}
          {logs.moreError !== null && (
            <RequestError failure={logs.moreError} onRetry={loadMore} />
          )}
          {logs.hasMore && logs.moreError === null && (
            <button
              type="button"
              className="sw-button sw-button--quiet"
              disabled={logs.loadingMore}
              aria-busy={logs.loadingMore}
              onClick={loadMore}
            >
              {logs.loadingMore ? 'Loading more…' : 'Load more'}
            </button>
          )}
        </>
      )}
    </section>
  );
}

/** Props for {@link VolumeSummary}. */
interface VolumeSummaryProps {
  /** The histogram buckets. */
  readonly buckets: readonly HistogramBucket[];
  /** The search they count. */
  readonly search: LogSearchState;
  /** The resolved range. */
  readonly range: ReturnType<typeof resolveTimeRange>;
  /** How many rows are listed, or null while they load. */
  readonly shown: number | null;
  /** Narrows the search to a range dragged on the chart. */
  readonly onBrush: (startMs: number, endMs: number) => void;
}

/**
 * Shows the histogram and the real number of matching records.
 *
 * @param props - The buckets, search, range, how many rows are listed and
 *   the brush handler.
 * @returns The summary.
 */
function VolumeSummary({
  buckets,
  search,
  range,
  shown,
  onBrush,
}: VolumeSummaryProps) {
  const total = buckets.reduce((sum, bucket) => sum + bucket.count, 0);
  const bars = layoutHistogram(buckets, range, histogramBucket(search, range));
  return (
    <>
      <p className="sw-total" data-testid="log-total">
        <strong>{formatCount(total)}</strong> matching{' '}
        {total === 1 ? 'log' : 'logs'}
        {shown !== null && total > 0 && <> · showing {formatCount(shown)}</>}
        {total > SEARCH_LIMIT && (
          <>
            {' '}
            · the newest {formatCount(SEARCH_LIMIT)} can be listed; narrow the
            search to see more
          </>
        )}
      </p>
      <Histogram bars={bars} total={total} range={range} onBrush={onBrush} />
    </>
  );
}

/** Props for {@link LogResults}. */
interface LogResultsProps {
  /** The records. */
  readonly items: readonly LogEntry[];
  /** Pushes a route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Lists log records newest first; arrow keys move between rows and Enter
 * opens one.
 *
 * @param props - The records and the navigator.
 * @returns The list.
 */
function LogResults({ items, navigate }: LogResultsProps) {
  const [openKey, setOpenKey] = useState<string | null>(null);
  return (
    <ol className="sw-logs" aria-label="Log results" onKeyDown={moveRowFocus}>
      {items.map((entry, index) => {
        const key = logKey(entry, index);
        const open = key === openKey;
        return (
          <li key={key} className="sw-log">
            <button
              type="button"
              className="sw-log__row"
              data-nav-row=""
              aria-expanded={open}
              onClick={() => {
                setOpenKey(open ? null : key);
              }}
            >
              <Timestamp
                className="sw-log__time"
                unixNano={entry.timestampUnixNano}
              />
              <span
                className={`sw-sev sw-sev--${entry.severity.toLowerCase()}`}
              >
                {entry.severity}
              </span>
              <span className="sw-log__service">{entry.service}</span>
              <span className="sw-log__body">{entry.body}</span>
            </button>
            {open && <LogDetail entry={entry} navigate={navigate} />}
          </li>
        );
      })}
    </ol>
  );
}
