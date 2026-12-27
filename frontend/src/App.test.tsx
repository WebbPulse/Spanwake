import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { OrgProvider } from '@webbpulse/tenancy/react';
import { AuthProvider } from '@webbpulse/auth/react';
import { App } from './App';
import { appConfig } from './config/app';
import { createOrgListClient, PROFILE_PATH } from './orgs/client';
import { FakeApi } from './test/FakeApi';
import { accepted, makeClient, makeSpan } from './test/fixtures';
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
    startTrace: vi.fn(() => Promise.resolve(accepted('t1'))),
    readTracePage: vi.fn(() =>
      Promise.resolve({
        items: [makeSpan({ traceId: TRACE })],
        nextPageToken: null,
      })
    ),
  });
}

/** Renders the console for a signed-in user, with queries that never finish. */
function renderApp(): void {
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
          <App queryClientFor={() => client} projects={makeProjectsClient()} />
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

  it('opens the projects screen the URL names', async () => {
    window.history.replaceState(null, '', '/?view=projects');

    renderApp();
    await screen.findByTestId('page-console');

    expect(screen.getByTestId('page-projects')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Projects' })).toHaveClass(
      'sw-nav--active'
    );
  });
});
