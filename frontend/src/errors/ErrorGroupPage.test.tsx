import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import type { ConsoleRoute } from '../navigation/route';
import {
  makeErrorDetail,
  makeErrorGroup,
  makeErrorsClient,
  makeFrame,
} from '../test/errorFixtures';
import type { ErrorGroupsClient } from './client';
import { ErrorGroupsClientContext } from './context';
import { ErrorGroupPage } from './ErrorGroupPage';
import { DEFAULT_ERROR_SEARCH } from './filters';
import type { ErrorGroupDetail } from './schemas';

const HOSTILE = '<img src=x onerror="alert(1)"><a href="javascript:x">y</a>';
const FROM = { ...DEFAULT_ERROR_SEARCH, service: 'checkout' };

/**
 * Renders the page for a group.
 *
 * @param detail - The group the API answers with.
 * @param overrides - The error calls the test stubs.
 * @returns The navigator mock.
 */
function renderPage(
  detail: ErrorGroupDetail,
  overrides: Partial<ErrorGroupsClient> = {}
) {
  const navigate = vi.fn<(route: ConsoleRoute) => void>();
  const client = makeErrorsClient({
    readGroup: () => Promise.resolve(detail),
    readHourly: () =>
      Promise.resolve([
        { hour: '2026-12-27T08:00:00Z', count: 0 },
        { hour: '2026-12-27T09:00:00Z', count: 5 },
      ]),
    ...overrides,
  });
  render(
    <ErrorGroupsClientContext value={client}>
      <ErrorGroupPage
        orgId="org"
        groupId={detail.groupId}
        from={FROM}
        navigate={navigate}
      />
    </ErrorGroupsClientContext>
  );
  return navigate;
}

describe('ErrorGroupPage', () => {
  it('shows the group, its latest event and where it happens', async () => {
    renderPage(makeErrorDetail());

    expect(
      await screen.findByRole('heading', {
        name: 'TimeoutError: The bank did not answer.',
      })
    ).toBeInTheDocument();
    expect(screen.getByTestId('error-summary')).toHaveTextContent(
      '1,234 events'
    );
    expect(screen.getByTestId('error-utc-time')).toHaveTextContent(
      '2026-12-27 09:30:00.125Z'
    );
    expect(screen.getByRole('table', { name: 'Tags' })).toHaveTextContent(
      'regionus-west-2'
    );
    expect(screen.getByRole('table', { name: 'Releases' })).toHaveTextContent(
      '1.4.21,200All others34'
    );
    expect(
      screen.getByRole('table', { name: 'Environments' })
    ).toHaveTextContent('production1,234');
  });

  it('opens the tenant’s frames and folds each run of library frames', async () => {
    renderPage(makeErrorDetail());

    const frames = await screen.findByRole('list', { name: 'Stack frames' });
    expect(within(frames).getByTestId('frame-app')).toBeVisible();
    expect(within(frames).getByTestId('frame-app')).toHaveTextContent(
      'charge_cardpayments/charge.py:42 in payments.charge'
    );
    const first = within(frames).getByText('2 library frames');
    expect(within(frames).getByText('1 library frame')).toBeInTheDocument();
    expect(first.closest('details')).not.toHaveAttribute('open');
    expect(
      screen.getByText('Raw stack trace').closest('details')
    ).not.toHaveAttribute('open');
  });

  it('opens library frames when there are no others', async () => {
    renderPage(makeErrorDetail({}, { frames: [makeFrame({ inApp: false })] }));
    const summary = await screen.findByText('1 library frame');
    expect(summary.closest('details')).toHaveAttribute('open');
  });

  it('opens the raw text when no frame was parsed', async () => {
    renderPage(makeErrorDetail({}, { frames: [] }));

    const summary = await screen.findByText('Raw stack trace');
    expect(summary.closest('details')).toHaveAttribute('open');
  });

  it('says when an event has no stack trace', async () => {
    renderPage(makeErrorDetail({}, { frames: [], stacktrace: '' }));

    expect(
      await screen.findByText('This event has no stack trace.')
    ).toBeInTheDocument();
  });

  it('links to the event’s trace and back to the filtered list', async () => {
    const navigate = renderPage(makeErrorDetail());

    fireEvent.click(await screen.findByRole('link', { name: /^Open trace/ }));
    expect(navigate).toHaveBeenLastCalledWith({
      view: 'trace',
      traceId: 'a'.repeat(32),
      spanId: '2'.repeat(16),
      aroundMs: Date.parse('2026-12-27T09:30:00.125Z'),
      from: null,
    });
    fireEvent.click(screen.getByRole('link', { name: '← Errors' }));
    expect(navigate).toHaveBeenLastCalledWith({ view: 'errors', search: FROM });
  });

  it('renders every hostile string as text, with no element or link from it', async () => {
    const values = { values: [{ value: HOSTILE, count: 1 }], other: 0 };
    renderPage(
      makeErrorDetail(
        {
          title: HOSTILE,
          culprit: HOSTILE,
          releases: values,
          environmentCounts: values,
        },
        {
          message: HOSTILE,
          stacktrace: HOSTILE,
          service: HOSTILE,
          environment: HOSTILE,
          release: HOSTILE,
          traceId: 'javascript:alert(1)',
          tags: { [HOSTILE]: HOSTILE, link: 'https://evil.example' },
          frames: [
            makeFrame({
              function: HOSTILE,
              module: HOSTILE,
              filename: 'javascript:alert(1)',
            }),
          ],
        }
      )
    );

    expect(await screen.findByTestId('error-message')).toHaveTextContent(
      HOSTILE
    );
    expect(screen.getAllByText(HOSTILE).length).toBeGreaterThanOrEqual(10);
    expect(document.querySelector('img, script, iframe')).toBeNull();
    expect(screen.getAllByRole('link').map((link) => link.textContent)).toEqual(
      ['← Errors']
    );
  });

  it('changes the status, keeps the event and offers the way back', async () => {
    const setState = vi.fn<ErrorGroupsClient['setState']>(
      (_orgId, _groupId, state) => Promise.resolve(makeErrorGroup({ state }))
    );
    renderPage(makeErrorDetail(), { setState });
    fireEvent.click(await screen.findByRole('button', { name: 'Resolve' }));

    expect(
      await screen.findByText('This error is now resolved.')
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId('status-outcome')).toHaveFocus();
    });
    expect(setState.mock.calls[0]?.slice(0, 3)).toEqual([
      'org',
      '1'.repeat(32),
      'resolved',
    ]);
    expect(screen.getByTestId('error-state')).toHaveTextContent('Resolved');
    expect(screen.getByTestId('frame-app')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Resolve' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Reopen' }));
    expect(
      await screen.findByText('This error is now unresolved.')
    ).toBeInTheDocument();
  });

  it('says why a status change was refused and keeps the status', async () => {
    renderPage(makeErrorDetail(), {
      setState: () =>
        Promise.reject(new ApiError(403, 'Your role cannot do this.')),
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Ignore' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Your role cannot do this.'
    );
    expect(screen.getByTestId('error-state')).toHaveTextContent('Unresolved');
  });

  it('charts the events per hour, or says there were none', async () => {
    renderPage(makeErrorDetail());
    expect(
      await screen.findByRole('group', {
        name: /^5 events in the last 24 hours\./,
      })
    ).toBeInTheDocument();
  });

  it('says when a day had no events', async () => {
    renderPage(makeErrorDetail(), {
      readHourly: () =>
        Promise.resolve([{ hour: '2026-12-27T09:00:00Z', count: 0 }]),
    });

    expect(
      await screen.findByText('No events in the last 24 hours.')
    ).toBeInTheDocument();
  });

  it('says when there is no such group', async () => {
    renderPage(makeErrorDetail(), {
      readGroup: () =>
        Promise.reject(new ApiError(404, 'No such error group.')),
    });

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'No such error group.'
    );
  });
});
