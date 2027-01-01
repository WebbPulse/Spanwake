import { fireEvent, render, screen, within } from '@testing-library/react';
import {
  createPendingGate,
  expectNoPlaceholderWhilePending,
} from '@webbpulse/vitest-config/pending';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { QueryClient } from '../api/client';
import { QueryClientContext } from '../api/hooks';
import type { QueryAccepted } from '../api/schemas';
import { DEFAULT_LOG_SEARCH } from '../logs/filters';
import {
  accepted,
  BASE_NANO,
  makeClient,
  makeLog,
  makeSpan,
} from '../test/fixtures';
import { DEFAULT_TRACE_SEARCH } from './filters';
import { TracePage } from './TracePage';

const TRACE = 'a'.repeat(32);
const ROOT = '1'.repeat(16);
const CHILD = '2'.repeat(16);
const FROM = {
  ...DEFAULT_TRACE_SEARCH,
  services: ['checkout'],
  errorsOnly: true,
};

/**
 * Wraps the page in a query client.
 *
 * @param client - The client to provide.
 * @returns A wrapper component.
 */
function withClient(client: QueryClient) {
  return function Wrapper({ children }: { readonly children: ReactNode }) {
    return <QueryClientContext value={client}>{children}</QueryClientContext>;
  };
}

/**
 * Builds a client serving a two-span trace and its logs.
 *
 * @returns The client.
 */
function traceClient(): QueryClient {
  return makeClient({
    startTrace: vi.fn(() => Promise.resolve(accepted('t1'))),
    readTracePage: vi.fn(() =>
      Promise.resolve({
        items: [
          makeSpan({
            spanId: ROOT,
            name: 'POST /checkout',
            durationNs: 40_000_000,
          }),
          makeSpan({
            spanId: CHILD,
            parentSpanId: ROOT,
            name: 'INSERT orders',
            service: 'postgres',
            status: 'error',
            statusMessage: 'deadlock',
            timestampUnixNano: BASE_NANO + 10_000_000,
            durationNs: 20_000_000,
            attributes: { 'db.system': 'postgresql' },
          }),
        ],
        nextPageToken: null,
      })
    ),
    startLogSearch: vi.fn(() => Promise.resolve(accepted('l1'))),
    readLogPage: vi.fn(() =>
      Promise.resolve({
        items: [
          makeLog({
            traceId: TRACE,
            spanId: CHILD,
            body: 'deadlock detected',
            severity: 'ERROR',
          }),
          makeLog({ traceId: 'other', spanId: CHILD, body: 'unrelated' }),
        ],
        nextPageToken: null,
      })
    ),
  });
}

describe('TracePage', () => {
  it('shows a loading state, not empty text, while the trace loads', async () => {
    const gate = createPendingGate<QueryAccepted>();
    const client = makeClient({ startTrace: vi.fn(() => gate.promise) });

    await expectNoPlaceholderWhilePending(
      <TracePage
        traceId={TRACE}
        spanId={null}
        aroundMs={null}
        from={null}
        navigate={vi.fn()}
      />,
      {
        pending: gate,
        extraText: [
          'No spans were found for this trace in the searched window.',
        ],
        renderOptions: { wrapper: withClient(client) },
      }
    );

    expect(
      screen.getByRole('status', { name: 'Loading trace' })
    ).toBeInTheDocument();
  });

  it('draws the waterfall with each span’s logs counted inline', async () => {
    const client = traceClient();

    render(
      <TracePage
        traceId={TRACE}
        spanId={null}
        aroundMs={null}
        from={null}
        navigate={vi.fn()}
      />,
      { wrapper: withClient(client) }
    );

    expect(await screen.findByTestId('trace-summary')).toHaveTextContent(
      '2 spans · 2 services · 40.0 ms'
    );
    const traceLogs = await screen.findByRole('list', { name: 'Trace logs' });
    const spans = within(
      screen.getByRole('list', { name: 'Spans' })
    ).getAllByRole('button');
    expect(spans.map((span) => span.textContent)).toEqual([
      'checkout POST /checkout40.0 ms',
      'postgres INSERT orders1 log20.0 ms',
    ]);
    expect(within(traceLogs).getAllByRole('listitem')).toHaveLength(1);
    expect(
      within(traceLogs).getByText('deadlock detected')
    ).toBeInTheDocument();
    expect(client.startTrace).toHaveBeenCalledWith(
      { trace_id: TRACE, time_range: null },
      expect.any(AbortSignal)
    );
  });

  it.each([
    ['the trace list it was opened from', FROM, '← Traces', 'traces', FROM],
    ['the logs otherwise', null, '← Logs', 'logs', DEFAULT_LOG_SEARCH],
  ])('links back to %s', (_case, from, name, view, search) => {
    const navigate = vi.fn();
    render(
      <TracePage
        traceId={TRACE}
        spanId={null}
        aroundMs={null}
        from={from}
        navigate={navigate}
      />,
      { wrapper: withClient(traceClient()) }
    );

    fireEvent.click(screen.getByRole('link', { name }));

    expect(navigate).toHaveBeenCalledExactlyOnceWith({ view, search });
  });

  it('selects a span through the URL', async () => {
    const navigate = vi.fn();
    render(
      <TracePage
        traceId={TRACE}
        spanId={null}
        aroundMs={5}
        from={FROM}
        navigate={navigate}
      />,
      { wrapper: withClient(traceClient()) }
    );

    fireEvent.click(
      await screen.findByRole('button', { name: /INSERT orders/ })
    );

    expect(navigate).toHaveBeenCalledWith({
      view: 'trace',
      traceId: TRACE,
      spanId: CHILD,
      aroundMs: 5,
      from: FROM,
    });
  });

  it('shows the selected span with its attributes and logs', async () => {
    render(
      <TracePage
        traceId={TRACE}
        spanId={CHILD}
        aroundMs={null}
        from={null}
        navigate={vi.fn()}
      />,
      { wrapper: withClient(traceClient()) }
    );

    const detail = await screen.findByTestId('span-detail');
    expect(within(detail).getByText('error: deadlock')).toBeInTheDocument();
    expect(within(detail).getByText('+10.0 ms')).toBeInTheDocument();
    expect(
      within(detail).getByRole('rowheader', { name: 'db.system' })
    ).toBeInTheDocument();
    expect(
      await within(detail).findByText('deadlock detected')
    ).toBeInTheDocument();
    expect(
      within(detail).getByRole('list', { name: 'Span logs' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /INSERT orders/ })
    ).toHaveAttribute('aria-pressed', 'true');
  });

  it('moves between spans with the arrow keys', async () => {
    render(
      <TracePage
        traceId={TRACE}
        spanId={null}
        aroundMs={null}
        from={null}
        navigate={vi.fn()}
      />,
      { wrapper: withClient(traceClient()) }
    );
    const root = await screen.findByRole('button', { name: /POST \/checkout/ });
    root.focus();

    fireEvent.keyDown(root, { key: 'End' });

    expect(screen.getByRole('button', { name: /INSERT orders/ })).toHaveFocus();
  });

  it('says when the search for its logs reached the API’s limit', async () => {
    const client = traceClient();
    render(
      <TracePage
        traceId={TRACE}
        spanId={null}
        aroundMs={null}
        from={null}
        navigate={vi.fn()}
      />,
      {
        wrapper: withClient({
          ...client,
          readLogPage: vi.fn(() =>
            Promise.resolve({
              items: Array.from({ length: 1000 }, () =>
                makeLog({ traceId: 'c'.repeat(32) })
              ),
              nextPageToken: null,
            })
          ),
        }),
      }
    );

    expect(await screen.findByText(/Only the newest 1,000 logs/)).toBeVisible();
    expect(
      screen.queryByText('No logs carry this trace id.')
    ).not.toBeInTheDocument();
  });

  it('says so when the trace has no spans in the window', async () => {
    const client = makeClient({
      startTrace: vi.fn(() => Promise.resolve(accepted('t1'))),
      readTracePage: vi.fn(() =>
        Promise.resolve({ items: [], nextPageToken: null })
      ),
    });

    render(
      <TracePage
        traceId={TRACE}
        spanId={null}
        aroundMs={null}
        from={null}
        navigate={vi.fn()}
      />,
      { wrapper: withClient(client) }
    );

    expect(await screen.findByText(/No spans were found/)).toBeInTheDocument();
    expect(client.startLogSearch).not.toHaveBeenCalled();
  });
});
