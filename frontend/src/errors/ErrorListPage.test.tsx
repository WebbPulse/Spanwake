import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import { CatalogClientContext, type CatalogClient } from '../logs/catalog';
import type { ConsoleRoute } from '../navigation/route';
import { makeCatalogClient, makeCatalogPage } from '../test/catalogFixtures';
import {
  makeErrorGroup,
  makeErrorPage,
  makeErrorsClient,
} from '../test/errorFixtures';
import { BULK_CONCURRENCY } from './bulk';
import type { ErrorGroupsClient } from './client';
import { ErrorGroupsClientContext } from './context';
import { ErrorListPage } from './ErrorListPage';
import { DEFAULT_ERROR_SEARCH, type ErrorSearchState } from './filters';
import type { ErrorGroup } from './schemas';

const FIRST = makeErrorGroup({ groupId: 'a'.repeat(32), title: 'First' });
const SECOND = makeErrorGroup({ groupId: 'b'.repeat(32), title: 'Second' });
const THIRD = makeErrorGroup({ groupId: 'c'.repeat(32), title: 'Third' });
const ALL = [FIRST, SECOND, THIRD];

/**
 * Answers a state change as the API does.
 *
 * @param _orgId - The org, unused.
 * @param groupId - The group.
 * @param state - The new state.
 * @returns The changed group.
 */
const accept: ErrorGroupsClient['setState'] = (_orgId, groupId, state) => {
  const group = ALL.find((entry) => entry.groupId === groupId);
  return group === undefined
    ? Promise.reject(new Error('Unknown group.'))
    : Promise.resolve({ ...group, state });
};

/**
 * Lists groups on one page.
 *
 * @param groups - The groups.
 * @returns The listing call.
 */
function listing(groups: readonly ErrorGroup[]) {
  return vi.fn<ErrorGroupsClient['listGroups']>(() =>
    Promise.resolve(makeErrorPage(groups))
  );
}

/**
 * Renders the page over stubbed clients.
 *
 * @param overrides - The error calls the test stubs.
 * @param search - The search the URL names.
 * @returns The navigator mock.
 */
function renderPage(
  overrides: Partial<ErrorGroupsClient>,
  search: ErrorSearchState = DEFAULT_ERROR_SEARCH
) {
  const navigate = vi.fn<(route: ConsoleRoute) => void>();
  const client = makeErrorsClient({
    readHourly: () =>
      Promise.resolve([
        { hour: '2026-12-27T08:00:00Z', count: 0 },
        { hour: '2026-12-27T09:00:00Z', count: 5 },
      ]),
    ...overrides,
  });
  const catalog = makeCatalogClient({
    listCatalog: vi.fn<CatalogClient['listCatalog']>((_orgId, kind) =>
      Promise.resolve(
        makeCatalogPage(kind, kind === 'service' ? ['api', 'checkout'] : [])
      )
    ),
  });
  render(
    <CatalogClientContext value={catalog}>
      <ErrorGroupsClientContext value={client}>
        <ErrorListPage orgId="org" search={search} navigate={navigate} />
      </ErrorGroupsClientContext>
    </CatalogClientContext>
  );
  return navigate;
}

/**
 * Finds a group's checkbox.
 *
 * @param title - The group's title.
 * @returns The checkbox.
 */
function checkbox(title: string): Promise<HTMLElement> {
  return screen.findByRole('checkbox', { name: `Select ${title}` });
}

describe('ErrorListPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists each group with its counts, places and hourly chart', async () => {
    renderPage({ listGroups: listing([makeErrorGroup()]) });

    const row = await screen.findByTestId('error-row');
    expect(row).toHaveTextContent('TimeoutError: The bank did not answer.');
    expect(row).toHaveTextContent('payments.charge in charge_card');
    expect(row).toHaveTextContent('1,234 events');
    expect(row).toHaveTextContent('checkout');
    expect(row).toHaveTextContent('production');
    expect(
      await within(row).findByRole('img', {
        name: '5 events in the last 2 hours',
      })
    ).toBeInTheDocument();
    expect(screen.getByTestId('error-total')).toHaveTextContent(
      '1 matching error'
    );
  });

  it('puts the edited filters in the URL on submit', async () => {
    const navigate = renderPage({ listGroups: listing([]) });
    const picker = await screen.findByRole('button', { name: 'Add service' });
    await waitFor(() => {
      expect(picker).toBeEnabled();
    });

    fireEvent.click(screen.getByRole('radio', { name: 'Ignored' }));
    fireEvent.click(picker);
    fireEvent.click(screen.getByRole('option', { name: 'api' }));
    fireEvent.click(screen.getByRole('option', { name: 'checkout' }));
    fireEvent.keyDown(
      screen.getByRole('combobox', { name: 'Search services' }),
      { key: 'Escape' }
    );
    fireEvent.change(screen.getByLabelText('Sort'), {
      target: { value: 'event_count' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));

    expect(navigate).toHaveBeenCalledWith({
      view: 'errors',
      search: {
        state: 'ignored',
        service: 'checkout',
        environment: null,
        sort: 'event_count',
      },
    });
  });

  it('says which status is empty and whether filters narrowed it', async () => {
    renderPage(
      { listGroups: listing([]) },
      { ...DEFAULT_ERROR_SEARCH, state: 'resolved', service: 'api' }
    );

    expect(
      await screen.findByText('No resolved errors match these filters.')
    ).toBeInTheDocument();
  });

  it('reports a failed read and reads again on retry', async () => {
    const listGroups = listing([FIRST]).mockRejectedValueOnce(
      new ApiError(503, 'Down for a moment.')
    );
    renderPage({ listGroups });

    fireEvent.click(
      await screen.findByRole('button', { name: /retry|try again/i })
    );

    expect(await checkbox('First')).toBeInTheDocument();
  });

  it('keeps the selection and the first page’s total as pages arrive', async () => {
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        observe = vi.fn();
        disconnect = vi.fn();
        unobserve = vi.fn();
      }
    );
    const listGroups = vi.fn<ErrorGroupsClient['listGroups']>(
      (_orgId, _search, cursor) =>
        Promise.resolve(
          cursor === null
            ? makeErrorPage([FIRST, SECOND], { nextCursor: 'c2', total: 3 })
            : makeErrorPage([SECOND, THIRD], { total: null })
        )
    );
    renderPage({ listGroups });

    fireEvent.click(await checkbox('First'));
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));

    expect(await checkbox('Third')).not.toBeChecked();
    expect(await checkbox('First')).toBeChecked();
    expect(screen.getAllByTestId('error-row')).toHaveLength(3);
    expect(screen.getByTestId('error-total')).toHaveTextContent(
      '3 matching errors'
    );
    expect(screen.getByTestId('error-selected')).toHaveTextContent(
      '1 error selected'
    );
    expect(
      screen.getByRole('checkbox', { name: 'Select all listed' })
    ).toBePartiallyChecked();
  });

  it('resolves every selected group and takes them off the list', async () => {
    const setState = vi.fn(accept);
    renderPage({ listGroups: listing(ALL), setState });
    await checkbox('First');

    fireEvent.click(
      screen.getByRole('checkbox', { name: 'Select all listed' })
    );
    fireEvent.click(await checkbox('Second'));
    fireEvent.click(screen.getByRole('button', { name: 'Resolve' }));

    expect(await screen.findByText('Resolved 2 errors.')).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId('bulk-outcome')).toHaveFocus();
    });
    expect(setState.mock.calls.map(([, id, state]) => [id, state])).toEqual([
      [FIRST.groupId, 'resolved'],
      [THIRD.groupId, 'resolved'],
    ]);
    expect(screen.getAllByTestId('error-row')).toHaveLength(1);
    expect(screen.getByTestId('error-total')).toHaveTextContent(
      '1 matching error'
    );
  });

  it('names the groups that failed, says why and keeps them selected', async () => {
    const setState = vi.fn<ErrorGroupsClient['setState']>((...call) =>
      call[1] === SECOND.groupId
        ? Promise.reject(new ApiError(403, 'Your role cannot do this.'))
        : accept(...call)
    );
    renderPage(
      { listGroups: listing(ALL), setState },
      { ...DEFAULT_ERROR_SEARCH, state: null }
    );
    await checkbox('First');

    fireEvent.click(
      screen.getByRole('checkbox', { name: 'Select all listed' })
    );
    fireEvent.click(screen.getByRole('button', { name: 'Ignore' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      '1 of 3 errors could not be updated and stayed selected.'
    );
    expect(
      screen.getByRole('list', { name: 'Errors not updated' })
    ).toHaveTextContent('Second: Your role cannot do this.');
    expect(await checkbox('Second')).toBeChecked();
    expect(await checkbox('First')).not.toBeChecked();
    expect(
      screen.getAllByText('Ignored', { selector: '.sw-tag' })
    ).toHaveLength(2);
  });

  it('limits how many changes are in flight at once', async () => {
    const groups = Array.from({ length: BULK_CONCURRENCY + 2 }, (_, index) =>
      makeErrorGroup({
        groupId: String(index).repeat(32),
        title: `Group ${String(index)}`,
      })
    );
    const setState = vi.fn<ErrorGroupsClient['setState']>(
      () => new Promise<never>(() => undefined)
    );
    renderPage({ listGroups: listing(groups), setState });
    await checkbox('Group 0');

    fireEvent.click(
      screen.getByRole('checkbox', { name: 'Select all listed' })
    );
    fireEvent.click(screen.getByRole('button', { name: 'Resolve' }));

    expect(await screen.findByText('Updating…')).toBeInTheDocument();
    expect(setState).toHaveBeenCalledTimes(BULK_CONCURRENCY);
  });

  it('opens an error from its title, keeping the filters to come back to', async () => {
    const search = { ...DEFAULT_ERROR_SEARCH, service: 'checkout' };
    const navigate = renderPage({ listGroups: listing([FIRST]) }, search);

    fireEvent.click(await screen.findByRole('link', { name: 'First' }));

    expect(navigate).toHaveBeenCalledWith({
      view: 'error',
      groupId: FIRST.groupId,
      from: search,
    });
  });

  it('shows a title that looks like markup as text', async () => {
    const title = '<img src=x onerror="alert(1)">';
    renderPage({ listGroups: listing([makeErrorGroup({ title })]) });

    expect(await screen.findByText(title)).toBeInTheDocument();
    expect(document.querySelector('img')).toBeNull();
  });
});
