import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { App } from './App';
import { appConfig } from './config/app';
import { accepted, makeClient, makeSpan } from './test/fixtures';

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

describe('App', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('renders the console with the log search by default', () => {
    render(<App client={pendingClient()} />);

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

    render(<App client={pendingClient()} />);

    expect(screen.getByTestId('page-trace')).toBeInTheDocument();
    expect(await screen.findByTestId('trace-summary')).toHaveTextContent(
      '1 span'
    );
  });
});
