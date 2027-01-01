import { act, fireEvent, render, screen, within } from '@testing-library/react';
import {
  createPendingGate,
  expectNoPlaceholderWhilePending,
} from '@webbpulse/vitest-config/pending';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, NetworkError, type QueryClient } from '../api/client';
import { QueryClientContext } from '../api/hooks';
import type { QueryAccepted, ResultsPage, LogEntry } from '../api/schemas';
import { accepted, BASE_NANO, makeClient, makeLog } from '../test/fixtures';
import { stubListEnd } from '../test/listEnd';
import { makeCatalogClient, makeCatalogPage } from '../test/catalogFixtures';
import { CatalogClientContext } from './catalog';
import { DEFAULT_LOG_SEARCH } from './filters';
import { LogSearchPage } from './LogSearchPage';

const NOW = new Date('2026-12-26T12:00:00.000Z');
const fixedNow = () => NOW;
const TRACE = 'a'.repeat(32);

/** A catalog client that lists one value of each kind. */
const CATALOG = makeCatalogClient({
  listCatalog: (_orgId, kind) =>
    Promise.resolve(makeCatalogPage(kind, ['api'])),
});

/**
 * Wraps the page in a query client and a catalog client.
 *
 * @param client - The client to provide.
 * @returns A wrapper component.
 */
function withClient(client: QueryClient) {
  return function Wrapper({ children }: { readonly children: ReactNode }) {
    return (
      <QueryClientContext value={client}>
        <CatalogClientContext value={CATALOG}>{children}</CatalogClientContext>
      </QueryClientContext>
    );
  };
}

/**
 * Builds a client with a histogram and two pages of logs.
 *
 * @returns The client.
 */
function searchClient(): QueryClient {
  const pages = new Map<string | null, ResultsPage<LogEntry>>([
    [
      null,
      {
        items: [
          makeLog({
            body: 'payment declined',
            severity: 'ERROR',
            traceId: TRACE,
            spanId: 'b'.repeat(16),
          }),
          makeLog({ body: 'cart viewed', timestampUnixNano: BASE_NANO - 1000 }),
        ],
        nextPageToken: 'p2',
      },
    ],
    [
      'p2',
      { items: [makeLog({ body: 'session started' })], nextPageToken: null },
    ],
  ]);
  return makeClient({
    startHistogram: vi.fn(() => Promise.resolve(accepted('h1'))),
    readHistogramPage: vi.fn(() =>
      Promise.resolve({
        items: [
          {
            bucketStartUnixNano: Date.parse('2026-12-26T11:10:00.000Z') * 1e6,
            count: 1200,
            severity: 'INFO',
          },
          {
            bucketStartUnixNano: Date.parse('2026-12-26T11:40:00.000Z') * 1e6,
            count: 34,
            severity: 'ERROR',
          },
        ],
        nextPageToken: null,
      })
    ),
    startLogSearch: vi.fn(() => Promise.resolve(accepted('l1'))),
    readLogPage: vi.fn((_queryId: string, token: string | null) => {
      const page = pages.get(token);
      return page === undefined
        ? Promise.reject(new Error('bad token'))
        : Promise.resolve(page);
    }),
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('LogSearchPage', () => {
  it('shows loading states, not empty text, while the queries run', async () => {
    const histogram = createPendingGate<QueryAccepted>();
    const logs = createPendingGate<QueryAccepted>();
    const client = makeClient({
      startHistogram: vi.fn(() => histogram.promise),
      startLogSearch: vi.fn(() => logs.promise),
    });

    await expectNoPlaceholderWhilePending(
      <LogSearchPage
        orgId="org_1"
        search={DEFAULT_LOG_SEARCH}
        navigate={vi.fn()}
        now={fixedNow}
      />,
      {
        pending: [histogram, logs],
        extraText: ['No logs match this search.'],
        renderOptions: { wrapper: withClient(client) },
      }
    );

    expect(
      screen.getByRole('status', { name: 'Loading log volume' })
    ).toBeInTheDocument();
    expect(screen.getByTestId('log-volume')).toHaveClass('sw-volume--reserved');
    expect(
      screen.getByRole('status', { name: 'Loading logs' })
    ).toBeInTheDocument();
  });

  it('queries the URL search, shows the real total and reads on at the end of the list', async () => {
    const reachEnd = stubListEnd();
    const client = searchClient();
    const search = {
      ...DEFAULT_LOG_SEARCH,
      text: 'pay',
      severities: ['ERROR' as const],
      services: ['checkout'],
    };

    render(
      <LogSearchPage
        orgId="org_1"
        search={search}
        navigate={vi.fn()}
        now={fixedNow}
      />,
      { wrapper: withClient(client) }
    );

    expect(await screen.findByTestId('log-total')).toHaveTextContent(
      '1,234 matching logs · showing 2'
    );
    expect(client.startLogSearch).toHaveBeenCalledWith(
      {
        time_range: {
          start: '2026-12-26T11:00:00.000Z',
          end: '2026-12-26T12:00:00.000Z',
        },
        filter: {
          services: ['checkout'],
          environments: [],
          severities: ['ERROR'],
          text: 'pay',
        },
        limit: 1000,
      },
      expect.any(AbortSignal)
    );
    expect(client.startHistogram).toHaveBeenCalledWith(
      expect.objectContaining({ bucket: '1m', group_by: 'severity' }),
      expect.any(AbortSignal)
    );
    const list = screen.getByRole('list', { name: 'Log results' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);

    expect(screen.queryByText('session started')).not.toBeInTheDocument();
    await reachEnd();

    expect(
      await within(list).findByText('session started')
    ).toBeInTheDocument();
    expect(client.readLogPage).toHaveBeenLastCalledWith(
      'l1',
      'p2',
      100,
      expect.any(AbortSignal)
    );
    expect(screen.queryByTestId('list-end')).not.toBeInTheDocument();
    expect(screen.getByTestId('log-total')).toHaveTextContent('showing 3');
  });

  it('opens a record and links to its trace', async () => {
    const navigate = vi.fn();
    render(
      <LogSearchPage
        orgId="org_1"
        search={DEFAULT_LOG_SEARCH}
        navigate={navigate}
        now={fixedNow}
      />,
      {
        wrapper: withClient(searchClient()),
      }
    );

    fireEvent.click(
      await screen.findByRole('button', { name: /payment declined/ })
    );
    fireEvent.click(screen.getByRole('link', { name: `Open trace ${TRACE}` }));

    expect(navigate).toHaveBeenCalledWith({
      view: 'trace',
      traceId: TRACE,
      spanId: 'b'.repeat(16),
      aroundMs: BASE_NANO / 1e6,
      from: null,
    });
  });

  it('runs an edited search pinned to the moment it was submitted', async () => {
    const navigate = vi.fn();
    render(
      <LogSearchPage
        orgId="org_1"
        search={DEFAULT_LOG_SEARCH}
        navigate={navigate}
        now={fixedNow}
      />,
      {
        wrapper: withClient(searchClient()),
      }
    );

    fireEvent.change(
      screen.getByRole('searchbox', { name: 'Message contains' }),
      { target: { value: ' timeout ' } }
    );
    fireEvent.click(screen.getByRole('checkbox', { name: 'WARN' }));
    fireEvent.change(screen.getByRole('combobox', { name: 'Range' }), {
      target: { value: '24h' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));

    expect(navigate).toHaveBeenCalledWith({
      view: 'logs',
      search: {
        ...DEFAULT_LOG_SEARCH,
        text: 'timeout',
        severities: ['WARN'],
        range: '24h',
        until: NOW.toISOString(),
      },
    });
    await screen.findByTestId('log-total');
  });

  it('moves between results with the arrow keys', async () => {
    render(
      <LogSearchPage
        orgId="org_1"
        search={DEFAULT_LOG_SEARCH}
        navigate={vi.fn()}
        now={fixedNow}
      />,
      {
        wrapper: withClient(searchClient()),
      }
    );
    const first = await screen.findByRole('button', {
      name: /payment declined/,
    });
    const second = screen.getByRole('button', { name: /cart viewed/ });
    act(() => {
      first.focus();
    });

    fireEvent.keyDown(first, { key: 'ArrowDown' });
    expect(second).toHaveFocus();
    fireEvent.keyDown(second, { key: 'k' });
    expect(first).toHaveFocus();
  });

  it('says why the search failed', async () => {
    const client = makeClient({
      startHistogram: vi.fn(() =>
        Promise.reject(
          new ApiError(422, 'the time range may cover at most 7 days')
        )
      ),
      startLogSearch: vi.fn(() =>
        Promise.reject(new ApiError(401, 'A valid bearer token is required.'))
      ),
    });

    render(
      <LogSearchPage
        orgId="org_1"
        search={DEFAULT_LOG_SEARCH}
        navigate={vi.fn()}
        now={fixedNow}
      />,
      { wrapper: withClient(client) }
    );

    const alerts = await screen.findAllByRole('alert');
    expect(alerts.map((alert) => alert.textContent)).toEqual([
      'the time range may cover at most 7 days',
      'Your session has expired. Sign in again to continue.',
    ]);
  });

  it('runs a failed search again on retry', async () => {
    const startLogSearch = vi
      .fn<QueryClient['startLogSearch']>()
      .mockRejectedValueOnce(new ApiError(503, 'engine: connection reset'))
      .mockResolvedValue(accepted('l1'));
    render(
      <LogSearchPage
        orgId="org_1"
        search={DEFAULT_LOG_SEARCH}
        navigate={vi.fn()}
        now={fixedNow}
      />,
      { wrapper: withClient({ ...searchClient(), startLogSearch }) }
    );

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Spanwake could not complete this request');
    expect(alert).not.toHaveTextContent('connection reset');
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));

    expect(await screen.findByText('payment declined')).toBeVisible();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(startLogSearch).toHaveBeenCalledTimes(2);
  });

  it('keeps the loaded logs and retries only the page that failed', async () => {
    const client = searchClient();
    let reads = 0;
    const readLogPage: QueryClient['readLogPage'] = (...args) => {
      reads += 1;
      return reads === 2
        ? Promise.reject(new NetworkError(new TypeError('Failed to fetch')))
        : client.readLogPage(...args);
    };
    render(
      <LogSearchPage
        orgId="org_1"
        search={DEFAULT_LOG_SEARCH}
        navigate={vi.fn()}
        now={fixedNow}
      />,
      { wrapper: withClient({ ...client, readLogPage }) }
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));

    expect(await screen.findByText('session started')).toBeVisible();
    expect(screen.getByText('payment declined')).toBeVisible();
    expect(client.startLogSearch).toHaveBeenCalledTimes(1);
  });

  it('says so when nothing matches and offers a broader search', async () => {
    const client = makeClient({
      startHistogram: vi.fn(() => Promise.resolve(accepted('h1'))),
      readHistogramPage: vi.fn(() =>
        Promise.resolve({ items: [], nextPageToken: null })
      ),
      startLogSearch: vi.fn(() => Promise.resolve(accepted('l1'))),
      readLogPage: vi.fn(() =>
        Promise.resolve({ items: [], nextPageToken: null })
      ),
    });

    const navigate = vi.fn();
    render(
      <LogSearchPage
        orgId="org_1"
        search={{ ...DEFAULT_LOG_SEARCH, text: 'declined' }}
        navigate={navigate}
        now={fixedNow}
      />,
      { wrapper: withClient(client) }
    );

    expect(
      await screen.findByText('No logs match this search.')
    ).toBeInTheDocument();
    expect(await screen.findByTestId('log-total')).toHaveTextContent(
      '0 matching logs'
    );
    expect(screen.queryByRole('figure')).not.toBeInTheDocument();
    expect(screen.queryByTestId('histogram-plot')).not.toBeInTheDocument();
    expect(screen.getByTestId('log-volume')).not.toHaveClass(
      'sw-volume--reserved'
    );
    expect(screen.getByText('No logs match this search.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(navigate).toHaveBeenCalledWith({
      view: 'logs',
      search: DEFAULT_LOG_SEARCH,
    });
  });
});
