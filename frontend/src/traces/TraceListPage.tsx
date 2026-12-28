/**
 * The trace list page: filters and the matching traces, newest or slowest
 * first, each opening its waterfall.
 *
 * @packageDocumentation
 */

import { formatCount as formatListCount } from '@webbpulse/api-client';
import { useListEndTrigger } from '@webbpulse/api-client/react';
import { useMemo } from 'react';
import {
  usePagedQuery,
  useQueryClient,
  type PagedSource,
  type PagedState,
} from '../api/hooks';
import type { TraceSummary } from '../api/schemas';
import { formatCount, formatDuration, nanosToMillis } from '../format';
import { useLogFacets } from '../logs/catalog';
import { EmptySearch } from '../logs/EmptySearch';
import { resolveTimeRange } from '../logs/filters';
import { routeHref, type ConsoleRoute } from '../navigation/route';
import { moveRowFocus } from '../ui/keyboard';
import { RequestError } from '../ui/RequestError';
import { Loading } from '../ui/Status';
import { Timestamp } from '../ui/Timestamp';
import {
  toTraceSearchBody,
  TRACE_SEARCH_LIMIT,
  widenTraceSearch,
  type TraceSearchState,
} from './filters';
import { TraceSearchForm } from './TraceSearchForm';

/** The rows read per results page. */
const TRACE_PAGE_SIZE = 100;

/** Props for {@link TraceListPage}. */
export interface TraceListPageProps {
  /** The search the URL names. */
  readonly search: TraceSearchState;
  /** The org whose catalog fills the pickers. */
  readonly orgId: string;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** The clock; injectable for tests. */
  readonly now?: () => Date;
}

/**
 * Reads the system clock.
 *
 * @returns The current time.
 */
const systemNow = (): Date => new Date();

/**
 * Lists the traces that match the URL's filters and time range.
 *
 * @param props - The search, org, navigator and clock.
 * @returns The page.
 */
export function TraceListPage({
  search,
  orgId,
  navigate,
  now = systemNow,
}: TraceListPageProps) {
  const client = useQueryClient();
  const facets = useLogFacets(orgId);
  const range = useMemo(
    () => resolveTimeRange({ ...search, since: null }, now()),
    [search, now]
  );
  const source = useMemo<PagedSource<TraceSummary>>(
    () => ({
      async start(signal) {
        const accepted = await client.startTraceSearch(
          toTraceSearchBody(search, range),
          signal
        );
        await client.waitForQuery(accepted.queryId, signal);
        return accepted.queryId;
      },
      readPage: (queryId, token, signal) =>
        client.readTraceSearchPage(queryId, token, TRACE_PAGE_SIZE, signal),
    }),
    [client, search, range]
  );
  const [traces, loadMore] = usePagedQuery(source);

  return (
    <section
      className="sw-page"
      aria-labelledby="traces-heading"
      data-testid="page-traces"
    >
      <header className="sw-page__header">
        <h2 id="traces-heading">Traces</h2>
        <p className="sw-muted">
          <Timestamp unixNano={Date.parse(range.start) * 1e6} /> to{' '}
          <Timestamp unixNano={Date.parse(range.end) * 1e6} />
        </p>
      </header>
      <TraceSearchForm
        key={routeHref({ view: 'traces', search })}
        initial={search}
        facets={facets}
        orgId={orgId}
        navigate={navigate}
        onSearch={(next) => {
          navigate({
            view: 'traces',
            search: { ...next, until: now().toISOString() },
          });
        }}
      />
      {traces.status === 'loading' && <Loading label="Loading traces" />}
      {traces.status === 'error' && (
        <RequestError failure={traces.failure} onRetry={traces.retry} />
      )}
      {traces.status === 'ready' &&
        (traces.items.length === 0 ? (
          <EmptySearch
            message="No traces match this search."
            suggestion={widenTraceSearch(search)}
            onSearch={(next) => {
              navigate({ view: 'traces', search: next });
            }}
          />
        ) : (
          <TraceResults
            traces={traces}
            search={search}
            loadMore={loadMore}
            navigate={navigate}
          />
        ))}
    </section>
  );
}

/** Props for {@link TraceResults}. */
interface TraceResultsProps {
  /** The pages read so far. */
  readonly traces: Extract<
    PagedState<TraceSummary>,
    { readonly status: 'ready' }
  >;
  /** The search they match. */
  readonly search: TraceSearchState;
  /** Reads the next page. */
  readonly loadMore: () => void;
  /** Pushes a route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Lists the traces read so far and reads the next page as the end of the list
 * comes into view. Bars scale to the slowest trace listed. The count is a
 * lower bound while the API holds more traces than were read.
 *
 * @param props - The pages, their search, the page loader and the navigator.
 * @returns The count and the list.
 */
function TraceResults({
  traces,
  search,
  loadMore,
  navigate,
}: TraceResultsProps) {
  const { items, hasMore, loadingMore, moreError } = traces;
  const canLoadMore = hasMore && moreError === null;
  const end = useListEndTrigger({
    hasMore: canLoadMore,
    loading: loadingMore,
    onLoadMore: loadMore,
  });
  const capped = !hasMore && items.length >= TRACE_SEARCH_LIMIT;
  const slowestNs = items.reduce(
    (slowest, trace) => Math.max(slowest, trace.durationNs),
    0
  );
  return (
    <>
      <p className="sw-total" data-testid="trace-total">
        <strong>
          {formatListCount({
            total: null,
            totalIsLowerBound: false,
            loadedCount: items.length,
            hasMore: hasMore || capped,
          })}
        </strong>{' '}
        matching {items.length === 1 && !hasMore ? 'trace' : 'traces'}
        {capped && (
          <>
            {' '}
            · the {search.sort} {formatCount(TRACE_SEARCH_LIMIT)} can be listed;
            narrow the search to see more
          </>
        )}
      </p>
      <ol
        className="sw-logs"
        aria-label="Trace results"
        onKeyDown={moveRowFocus}
      >
        {items.map((trace) => (
          <li key={trace.traceId} className="sw-log sw-trace-item">
            <TraceRow
              trace={trace}
              slowestNs={slowestNs}
              search={search}
              navigate={navigate}
            />
          </li>
        ))}
      </ol>
      {moreError !== null && (
        <RequestError failure={moreError} onRetry={loadMore} />
      )}
      {canLoadMore && (
        <button
          ref={end.ref}
          type="button"
          className="sw-button sw-button--quiet"
          disabled={loadingMore}
          aria-busy={loadingMore}
          onClick={loadMore}
        >
          {loadingMore ? 'Loading more…' : 'Load more'}
        </button>
      )}
    </>
  );
}

/** Props for {@link TraceRow}. */
interface TraceRowProps {
  /** The trace. */
  readonly trace: TraceSummary;
  /** The slowest listed trace's duration, which fills the bar's track. */
  readonly slowestNs: number;
  /** The search to come back to from the waterfall. */
  readonly search: TraceSearchState;
  /** Pushes a route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Shows one trace's root operation, service, start, duration and counts, and
 * opens its waterfall when activated.
 *
 * @param props - The trace, the bar's scale, the search and the navigator.
 * @returns The row.
 */
function TraceRow({ trace, slowestNs, search, navigate }: TraceRowProps) {
  const failed = trace.errorCount > 0;
  const percent = slowestNs > 0 ? (trace.durationNs / slowestNs) * 100 : 0;
  return (
    <button
      type="button"
      data-nav-row=""
      className={`sw-trace-row${failed ? ' sw-span--error' : ''}`}
      onClick={() => {
        navigate({
          view: 'trace',
          traceId: trace.traceId,
          spanId: null,
          aroundMs: nanosToMillis(trace.startUnixNano),
          from: search,
        });
      }}
    >
      <span className="sw-trace-row__name">
        <span className="sw-span__service">{trace.rootService}</span>{' '}
        <span className="sw-span__name">{trace.rootOperation}</span>
      </span>{' '}
      <Timestamp className="sw-log__time" unixNano={trace.startUnixNano} />{' '}
      <span className="sw-span__track" aria-hidden="true">
        <span
          className="sw-span__bar"
          data-testid="trace-bar"
          style={{ width: `${String(percent)}%` }}
        />
      </span>
      <span className="sw-span__duration">
        {formatDuration(trace.durationNs)}
      </span>{' '}
      <span className="sw-trace-row__counts">
        <span className="sw-tag">
          {formatCount(trace.spanCount)}{' '}
          {trace.spanCount === 1 ? 'span' : 'spans'}
        </span>{' '}
        {failed && (
          <span className="sw-tag sw-tag--error">
            {formatCount(trace.errorCount)}{' '}
            {trace.errorCount === 1 ? 'error' : 'errors'}
          </span>
        )}
      </span>
    </button>
  );
}
