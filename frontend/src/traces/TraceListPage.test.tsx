import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import {
  createPendingGate,
  expectNoPlaceholderWhilePending,
} from '@webbpulse/vitest-config/pending';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NetworkError, type QueryClient } from '../api/client';
import { QueryClientContext } from '../api/hooks';
import type { QueryAccepted, ResultsPage, TraceSummary } from '../api/schemas';
import { CatalogClientContext, type CatalogClient } from '../logs/catalog';
import { routeHref, type ConsoleRoute } from '../navigation/route';
import { makeCatalogClient, makeCatalogPage } from '../test/catalogFixtures';
import {
  accepted,
  BASE_NANO,
  makeClient,
  makeTraceSummary,
} from '../test/fixtures';
import { DEFAULT_TRACE_SEARCH, type TraceSearchState } from './filters';
import { TraceListPage } from './TraceListPage';

const NOW = new Date('2026-12-26T12:00:00.000Z');
const UNTIL = `until=${encodeURIComponent(NOW.toISOString())}`;
const fixedNow = () => NOW;

/**
 * Builds a catalog with one service, one environment and two operations.
 *
 * @returns The catalog client.
 */
function makeCatalog(): CatalogClient {
  return makeCatalogClient({
    listCatalog: vi.fn<CatalogClient['listCatalog']>((_orgId, kind) =>
      Promise.resolve(
        makeCatalogPage(kind, [kind === 'service' ? 'checkout' : 'production'])
      )
    ),
    listOperations: vi.fn<CatalogClient['listOperations']>(() =>
      Promise.resolve(
        makeCatalogPage('operation', ['GET /cart', 'sum(a, b)', 'GET /cart'])
      )
    ),
  });
}

/**
 * Builds a client that answers a trace search with the given pages.
 *
 * @param pages - The pages, in order; each links to the next.
 * @returns The client.
 */
function searchClient(
  ...pages: readonly (readonly TraceSummary[])[]
): QueryClient {
  return makeClient({
    startTraceSearch: vi.fn(() => Promise.resolve(accepted('t1'))),
    readTraceSearchPage: vi.fn((_queryId: string, token: string | null) => {
      const index = token === null ? 0 : Number(token);
      return Promise.resolve({
        items: pages[index] ?? [],
        nextPageToken: index + 1 < pages.length ? String(index + 1) : null,
      });
    }),
  });
}

/** What {@link openPage} hands back. */
interface OpenedPage {
  /** Receives every route the page pushes. */
  readonly navigate: ReturnType<typeof vi.fn<(route: ConsoleRoute) => void>>;
  /** The URL the page pushed last. */
  readonly lastHref: () => string;
}

/**
 * Renders the page.
 *
 * @param client - The query client.
 * @param search - Changes to the default search.
 * @param catalog - The catalog client.
 * @returns The navigator and a reader for the last URL.
 */
function openPage(
  client: QueryClient,
  search: Partial<TraceSearchState> = {},
  catalog: CatalogClient = makeCatalog()
): OpenedPage {
  const navigate = vi.fn<(route: ConsoleRoute) => void>();
  render(
    <TraceListPage
      orgId="org_1"
      search={{ ...DEFAULT_TRACE_SEARCH, ...search }}
      navigate={navigate}
      now={fixedNow}
    />,
    { wrapper: withClients(client, catalog) }
  );
  return {
    navigate,
    lastHref: () => {
      const route = navigate.mock.lastCall?.[0];
      return route === undefined ? '' : routeHref(route);
    },
  };
}

/**
 * Wraps the page in its clients.
 *
 * @param client - The query client.
 * @param catalog - The catalog client.
 * @returns A wrapper component.
 */
function withClients(client: QueryClient, catalog: CatalogClient) {
  return function Wrapper({ children }: { readonly children: ReactNode }) {
    return (
      <QueryClientContext value={client}>
        <CatalogClientContext value={catalog}>{children}</CatalogClientContext>
      </QueryClientContext>
    );
  };
}

/** Submits the search form. */
function submit(): void {
  fireEvent.click(screen.getByRole('button', { name: 'Search' }));
}

/**
 * Opens a facet picker once the catalog has filled it.
 *
 * @param label - The picker's button.
 */
async function openPicker(label: string): Promise<void> {
  const picker = await screen.findByRole('button', { name: label });
  await waitFor(() => {
    expect(picker).toBeEnabled();
  });
  fireEvent.click(picker);
}

/**
 * Picks a value in a facet picker once the catalog offers it.
 *
 * @param label - The picker's button.
 * @param value - The value to pick.
 */
async function pick(label: string, value: string): Promise<void> {
  await openPicker(label);
  fireEvent.click(await screen.findByRole('option', { name: value }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('TraceListPage states', () => {
  it('shows a loading state, not empty text, while the search runs', async () => {
    const gate = createPendingGate<QueryAccepted>();
    const client = makeClient({ startTraceSearch: vi.fn(() => gate.promise) });

    await expectNoPlaceholderWhilePending(
      <TraceListPage
        orgId="org_1"
        search={DEFAULT_TRACE_SEARCH}
        navigate={vi.fn()}
        now={fixedNow}
      />,
      {
        pending: [gate],
        extraText: ['No traces match this search.'],
        renderOptions: { wrapper: withClients(client, makeCatalog()) },
      }
    );

    expect(
      screen.getByRole('status', { name: 'Loading traces' })
    ).toBeInTheDocument();
  });

  it('offers to clear the filters of a search that matched nothing', async () => {
    const page = openPage(searchClient([]), {
      services: ['checkout'],
      errorsOnly: true,
      sort: 'slowest',
    });

    expect(
      await screen.findByText('No traces match this search.')
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(page.lastHref()).toBe('?view=traces&sort=slowest');
  });

  it('offers a longer range when an unfiltered search matched nothing', async () => {
    const page = openPage(searchClient([]));

    fireEvent.click(
      await screen.findByRole('button', { name: 'Search the last 6h' })
    );
    expect(page.lastHref()).toBe('?view=traces&range=6h');
  });

  it('reports a failed search and runs it again on retry', async () => {
    const client = searchClient([makeTraceSummary()]);
    vi.mocked(client.startTraceSearch).mockRejectedValueOnce(
      new NetworkError('offline')
    );
    openPage(client);

    const alert = await screen.findByRole('alert');
    expect(
      screen.queryByText('No traces match this search.')
    ).not.toBeInTheDocument();
    fireEvent.click(within(alert).getByRole('button'));

    expect(await screen.findByTestId('trace-total')).toHaveTextContent(
      '1 matching trace'
    );
    expect(client.startTraceSearch).toHaveBeenCalledTimes(2);
  });
});

describe('TraceListPage results', () => {
  it('lists each trace and scales its bar to the slowest', async () => {
    openPage(
      searchClient([
        makeTraceSummary({ durationNs: 200e6, spanCount: 1200, errorCount: 2 }),
        makeTraceSummary({
          traceId: 'b'.repeat(32),
          rootService: 'search',
          rootOperation: 'GET /find',
          durationNs: 50e6,
          spanCount: 1,
        }),
      ])
    );

    const [first, second] = within(
      await screen.findByRole('list', { name: 'Trace results' })
    ).getAllByRole('button');
    expect(first).toHaveTextContent(/checkout GET \/cart/);
    expect(first).toHaveTextContent('1,200 spans');
    expect(first).toHaveTextContent('2 errors');
    expect(second).toHaveTextContent(/search GET \/find/);
    expect(second).toHaveTextContent('1 span');
    expect(second).not.toHaveTextContent('error');
    expect(
      screen.getAllByTestId('trace-bar').map((bar) => bar.style.width)
    ).toEqual(['100%', '25%']);
    expect(screen.getByTestId('trace-total')).toHaveTextContent(
      '2 matching traces'
    );
  });

  it('opens a trace’s waterfall from its row', async () => {
    const page = openPage(searchClient([makeTraceSummary()]), {
      errorsOnly: true,
    });

    fireEvent.click(await screen.findByRole('button', { name: /GET \/cart/ }));

    expect(page.navigate).toHaveBeenCalledExactlyOnceWith({
      view: 'trace',
      traceId: 'a'.repeat(32),
      spanId: null,
      aroundMs: Math.floor(BASE_NANO / 1e6),
      from: { ...DEFAULT_TRACE_SEARCH, errorsOnly: true },
    });
  });

  it('shows telemetry values as text, never as markup', async () => {
    const hostile = '<img src=x onerror=alert(1)>';
    openPage(
      searchClient([
        makeTraceSummary({ rootService: hostile, rootOperation: hostile }),
      ])
    );

    const list = await screen.findByRole('list', { name: 'Trace results' });
    expect(within(list).getAllByText(hostile)).toHaveLength(2);
    expect(list.querySelector('img, a')).toBeNull();
  });

  it('reads the next page when the end of the list comes into view', async () => {
    const reached: (() => void)[] = [];
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        /**
         * Keeps a way to report the observed element as in view.
         *
         * @param callback - The observer's callback.
         */
        constructor(
          callback: (entries: { isIntersecting: boolean }[]) => void
        ) {
          reached.push(() => {
            callback([{ isIntersecting: true }]);
          });
        }
        observe = vi.fn();
        unobserve = vi.fn();
        disconnect = vi.fn();
      }
    );
    const client = searchClient(
      [makeTraceSummary()],
      [makeTraceSummary({ traceId: 'b'.repeat(32), durationNs: 4e6 })]
    );
    openPage(client);

    expect(await screen.findByTestId('trace-total')).toHaveTextContent(
      '1+ matching traces'
    );
    expect(client.readTraceSearchPage).toHaveBeenCalledTimes(1);
    act(() => {
      reached.at(-1)?.();
    });

    expect(await screen.findByText('2')).toBeInTheDocument();
    expect(screen.getByTestId('trace-total')).toHaveTextContent(
      '2 matching traces'
    );
    expect(
      screen.getAllByTestId('trace-bar').map((bar) => bar.style.width)
    ).toEqual(['25%', '100%']);
    expect(
      screen.queryByRole('button', { name: 'Load more' })
    ).not.toBeInTheDocument();
  });

  it('keeps the rows when a later page fails, and retries only when asked', async () => {
    const client = searchClient(
      [makeTraceSummary()],
      [makeTraceSummary({ traceId: 'b'.repeat(32) })]
    );
    const readPage = vi.mocked(client.readTraceSearchPage);
    const first: ResultsPage<TraceSummary> = {
      items: [makeTraceSummary()],
      nextPageToken: '1',
    };
    readPage
      .mockResolvedValueOnce(first)
      .mockRejectedValueOnce(new NetworkError('offline'));
    openPage(client);

    const alert = await screen.findByRole('alert');
    expect(screen.getAllByTestId('trace-bar')).toHaveLength(1);
    expect(readPage).toHaveBeenCalledTimes(2);
    fireEvent.click(within(alert).getByRole('button'));

    expect(await screen.findByText('2')).toBeInTheDocument();
    expect(readPage).toHaveBeenCalledTimes(3);
  });

  it('says the list is cut short at the API’s limit', async () => {
    openPage(
      searchClient(
        Array.from({ length: 1000 }, (_, index) =>
          makeTraceSummary({ traceId: String(index).padStart(32, '0') })
        )
      ),
      { sort: 'slowest' }
    );

    const total = await screen.findByTestId('trace-total');
    expect(total).toHaveTextContent('1,000+ matching traces');
    expect(total).toHaveTextContent('the slowest 1,000 can be listed');
  });
});

describe('TraceListPage filters', () => {
  it('sends the URL’s filters to the API', async () => {
    const client = searchClient([]);
    openPage(client, {
      services: ['checkout'],
      environments: ['production'],
      operations: ['sum(a, b)'],
      minDurationMs: 1.5,
      maxDurationMs: 200,
      errorsOnly: true,
      sort: 'slowest',
      range: '6h',
      until: '2026-12-26T10:00:00.000Z',
    });
    await screen.findByText('No traces match this search.');

    expect(vi.mocked(client.startTraceSearch).mock.lastCall?.[0]).toEqual({
      time_range: {
        start: '2026-12-26T04:00:00.000Z',
        end: '2026-12-26T10:00:00.000Z',
      },
      filter: {
        services: ['checkout'],
        environments: ['production'],
        operations: ['sum(a, b)'],
        min_duration_ns: 1_500_000,
        max_duration_ns: 200_000_000,
        error: true,
      },
      sort: 'slowest',
      limit: 1000,
    });
  });

  it('sends no conditions for the default search', async () => {
    const client = searchClient([]);
    openPage(client);
    await screen.findByText('No traces match this search.');

    expect(vi.mocked(client.startTraceSearch).mock.lastCall?.[0]).toMatchObject(
      {
        filter: { min_duration_ns: null, max_duration_ns: null, error: null },
        sort: 'newest',
      }
    );
  });

  it.each([
    ['Add service', 'checkout', 'service=checkout'],
    ['Add environment', 'production', 'env=production'],
    ['Add operation', 'sum(a, b)', 'op=sum%28a%2C+b%29'],
  ])(
    'puts the value picked in “%s” in the URL',
    async (label, value, query) => {
      const page = openPage(searchClient([]));
      await pick(label, value);
      submit();
      expect(page.lastHref()).toBe(`?view=traces&${query}&${UNTIL}`);
    }
  );

  it.each([
    ['Min duration (ms)', '250', 'min=250'],
    ['Max duration (ms)', '0.5', 'max=0.5'],
    ['Range', '24h', 'range=24h'],
    ['Sort', 'slowest', 'sort=slowest'],
  ])('puts “%s” in the URL', (label, value, query) => {
    const page = openPage(searchClient([]));
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
    submit();
    expect(page.lastHref()).toBe(`?view=traces&${query}&${UNTIL}`);
  });

  it('puts the errors only filter in the URL and counts it', () => {
    const page = openPage(searchClient([]), { services: ['checkout'] });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Errors only' }));
    expect(
      screen.getByRole('button', { name: 'Filters (2)' })
    ).toBeInTheDocument();
    submit();
    expect(page.lastHref()).toBe(
      `?view=traces&service=checkout&errors=1&${UNTIL}`
    );
  });

  it('refuses a min duration above the max', () => {
    const page = openPage(searchClient([]), { maxDurationMs: 10 });
    fireEvent.change(screen.getByLabelText('Min duration (ms)'), {
      target: { value: '20' },
    });
    submit();

    expect(
      screen.getByText('The min duration must not be above the max.')
    ).toBeInTheDocument();
    expect(page.navigate).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('Max duration (ms)'), {
      target: { value: '30' },
    });
    submit();
    expect(page.lastHref()).toBe(`?view=traces&min=20&max=30&${UNTIL}`);
  });

  it('narrows the operations to the one service picked, offering each once', async () => {
    const catalog = makeCatalog();
    openPage(searchClient([]), {}, catalog);
    await pick('Add service', 'checkout');

    await openPicker('Add operation');
    expect(screen.getAllByRole('option', { name: 'GET /cart' })).toHaveLength(
      1
    );
    expect(
      vi
        .mocked(catalog.listOperations)
        .mock.calls.map(([orgId, service]) => [orgId, service])
    ).toEqual([
      ['org_1', null],
      ['org_1', 'checkout'],
    ]);
  });
});
