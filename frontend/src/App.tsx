import type { QueryClient } from './api/client';
import { QueryClientContext } from './api/hooks';
import { appConfig } from './config/app';
import { LogSearchPage } from './logs/LogSearchPage';
import { DEFAULT_LOG_SEARCH } from './logs/filters';
import { RouteLink } from './navigation/RouteLink';
import { useConsoleRoute } from './navigation/route';
import { TracePage } from './traces/TracePage';

/** Props for {@link App}. */
export interface AppProps {
  /** The query API client every view reads through. */
  readonly client: QueryClient;
}

/**
 * The Spanwake console: log search and the trace waterfall, picked by the URL.
 *
 * @param props - The query client.
 * @returns The page's root element.
 */
export function App({ client }: AppProps) {
  const [route, navigate] = useConsoleRoute();
  return (
    <QueryClientContext value={client}>
      <div className="sw-console" data-testid="page-console">
        <header className="sw-topbar">
          <h1 className="sw-brand">Spanwake</h1>
          <nav aria-label="Console">
            <RouteLink
              navigate={navigate}
              to={{ view: 'logs', search: DEFAULT_LOG_SEARCH }}
              className={
                route.view === 'logs' ? 'sw-nav sw-nav--active' : 'sw-nav'
              }
            >
              Logs
            </RouteLink>
          </nav>
        </header>
        <main className="sw-main">
          {route.view === 'trace' ? (
            <TracePage
              key={route.traceId}
              traceId={route.traceId}
              spanId={route.spanId}
              aroundMs={route.aroundMs}
              navigate={navigate}
            />
          ) : (
            <LogSearchPage search={route.search} navigate={navigate} />
          )}
        </main>
        <footer className="sw-footer" data-testid="console-api">
          API: {appConfig.apiBaseUrl}
        </footer>
      </div>
    </QueryClientContext>
  );
}
