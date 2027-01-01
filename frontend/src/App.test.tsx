import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { OrgProvider } from '@webbpulse/tenancy/react';
import { AuthProvider } from '@webbpulse/auth/react';
import { App } from './App';
import { appConfig } from './config/app';
import type { CatalogClient } from './logs/catalog';
import { createOrgListClient, PROFILE_PATH } from './orgs/client';
import { makeCatalogClient, makeCatalogPage } from './test/catalogFixtures';
import { FakeApi, ORG_A } from './test/FakeApi';
import {
  accepted,
  makeClient,
  makeSpan,
  makeTraceSummary,
} from './test/fixtures';
import { makeProjectsClient } from './test/projectFixtures';

const TRACE = 'a'.repeat(32);

/**
 * Builds a client whose queries never finish.
 *
 * @returns The client.
 */
function pendingClient() {
  return makeClient({
    startHistogram: vi.fn(() => new Promise<never>(() => undefined)),
    startLogSearch: vi.fn(() => new Promise<never>(() => undefined)),
    startTraceSearch: vi.fn(() => Promise.resolve(accepted('s1'))),
    readTraceSearchPage: vi.fn(() =>
      Promise.resolve({
        items: [makeTraceSummary({ traceId: TRACE })],
        nextPageToken: null,
      })
    ),
    startTrace: vi.fn(() => Promise.resolve(accepted('t1'))),
    readTracePage: vi.fn(() =>
      Promise.resolve({
        items: [makeSpan({ traceId: TRACE })],
        nextPageToken: null,
      })
    ),
  });
}

/**
 * Renders the console for a signed-in user, with queries that never finish.
 *
 * @param catalog - The catalog client.
 */
function renderApp(catalog: CatalogClient = makeCatalogClient()): void {
  const api = new FakeApi();
  const client = pendingClient();
  render(
    <MemoryRouter>
      <AuthProvider client={api.auth}>
        <OrgProvider
          client={createOrgListClient({
            baseUrl: 'https://api.example.test',
            auth: api.auth,
            probePath: '/health',
            fetch: api.fetch,
          })}
          path={PROFILE_PATH}
        >
          <App
            queryClientFor={() => client}
            projects={makeProjectsClient()}
            catalog={catalog}
          />
        </OrgProvider>
      </AuthProvider>
    </MemoryRouter>
  );
}

describe('App', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/');
    vi.unstubAllEnvs();
  });

  it('hides the API address outside a development build', async () => {
    vi.stubEnv('DEV', false);
    renderApp();
    await screen.findByTestId('page-console');
    expect(screen.queryByTestId('console-api')).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(appConfig.apiBaseUrl);
  });

  it('renders the console with the log search by default', async () => {
    renderApp();
    await screen.findByTestId('page-console');

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Spanwake'
    );
    expect(screen.getByTestId('page-console')).toBeInTheDocument();
    expect(screen.getByTestId('page-logs')).toBeInTheDocument();
    expect(screen.getByTestId('console-api')).toHaveTextContent(
      appConfig.apiBaseUrl
    );
  });

  it('opens the trace the URL names', async () => {
    window.history.replaceState(null, '', `/?view=trace&trace=${TRACE}`);

    renderApp();
    await screen.findByTestId('page-console');

    expect(screen.getByTestId('page-trace')).toBeInTheDocument();
    expect(await screen.findByTestId('trace-summary')).toHaveTextContent(
      '1 span'
    );
  });

  it.each(['/nowhere', '/?view=nowhere'])(
    'says %s does not exist and links back to the logs',
    async (url) => {
      window.history.replaceState(null, '', url);
      renderApp();

      expect(await screen.findByTestId('page-not-found')).toBeInTheDocument();
      expect(screen.queryByTestId('page-logs')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('link', { name: 'Go to logs' }));
      expect(await screen.findByTestId('page-logs')).toBeInTheDocument();
      expect(window.location.pathname).toBe(`/o/${ORG_A.slug}`);
    }
  );

  it('marks only the area on screen as current', async () => {
    window.history.replaceState(null, '', `/?view=trace&trace=${TRACE}`);
    renderApp();

    expect(await screen.findByRole('link', { name: 'Traces' })).toHaveAttribute(
      'aria-current',
      'page'
    );
    expect(screen.getByRole('link', { name: 'Logs' })).not.toHaveAttribute(
      'aria-current'
    );
  });

  it('folds the navigation away on Escape and after going to a page', async () => {
    renderApp();
    const toggle = await screen.findByRole('button', { name: 'Menu' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.keyDown(screen.getByRole('link', { name: 'Traces' }), {
      key: 'Escape',
    });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole('link', { name: 'Traces' }));
    expect(await screen.findByTestId('page-traces')).toBeInTheDocument();
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
  });

  it('opens the trace list from the navigation', async () => {
    renderApp();
    fireEvent.click(await screen.findByRole('link', { name: 'Traces' }));

    expect(await screen.findByTestId('page-traces')).toBeInTheDocument();
    expect(window.location.search).toContain('view=traces');
  });

  it('follows a link clicked as soon as the navigation shows', async () => {
    const observer = new MutationObserver(() => {
      const link = screen.queryByRole('link', { name: 'Traces' });
      if (link !== null) {
        observer.disconnect();
        link.click();
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });
    renderApp();

    expect(await screen.findByTestId('page-traces')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/o/acme');
    expect(window.location.search).toContain('view=traces');
  });

  it('keeps the trace list’s filters on the way to a span and back', async () => {
    const list = '?view=traces&service=checkout&errors=1&sort=slowest';
    window.history.replaceState(null, '', `/${list}`);

    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: /GET \/cart/ }));
    const spans = await screen.findByRole('list', { name: 'Spans' });
    fireEvent.click(within(spans).getByRole('button'));
    await screen.findByTestId('span-detail');
    fireEvent.click(screen.getByRole('link', { name: '← Traces' }));

    expect(await screen.findByTestId('page-traces')).toBeInTheDocument();
    expect(window.location.search).toBe(list);
  });

  it('opens the projects screen the URL names', async () => {
    window.history.replaceState(null, '', '/?view=projects');

    renderApp();
    await screen.findByTestId('page-console');

    expect(screen.getByTestId('page-projects')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Projects' })).toHaveClass(
      'sw-nav--active'
    );
  });

  it('puts a service picked from the current org’s catalog in the URL', async () => {
    const listCatalog = vi.fn<CatalogClient['listCatalog']>((_orgId, kind) =>
      Promise.resolve(
        makeCatalogPage(kind, kind === 'service' ? ['api', 'checkout'] : [])
      )
    );
    renderApp(makeCatalogClient({ listCatalog }));

    const picker = await screen.findByRole('button', { name: 'Add service' });
    await waitFor(() => {
      expect(picker).toBeEnabled();
    });
    fireEvent.click(picker);
    fireEvent.click(screen.getByRole('option', { name: 'checkout' }));
    fireEvent.keyDown(
      screen.getByRole('combobox', { name: 'Search services' }),
      { key: 'Escape' }
    );
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));

    expect(new URLSearchParams(window.location.search).get('service')).toBe(
      'checkout'
    );
    expect(listCatalog).toHaveBeenCalledWith(
      ORG_A.org_id,
      'service',
      expect.any(AbortSignal)
    );
  });

  it('keeps a service from a pasted link that the catalog does not hold', async () => {
    window.history.replaceState(null, '', '/?view=logs&service=chekout');
    renderApp(
      makeCatalogClient({
        listCatalog: vi.fn<CatalogClient['listCatalog']>((_orgId, kind) =>
          Promise.resolve(makeCatalogPage(kind, ['checkout']))
        ),
      })
    );

    expect(
      await screen.findByRole('button', {
        name: 'Remove service chekout, not seen in this org',
      })
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(new URLSearchParams(window.location.search).get('service')).toBe(
      'chekout'
    );
  });
});
