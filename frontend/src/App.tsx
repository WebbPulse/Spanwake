import type { QueryClient } from './api/client';
import { QueryClientContext } from './api/hooks';
import { appConfig } from './config/app';
import { LogSearchPage } from './logs/LogSearchPage';
import { DEFAULT_LOG_SEARCH } from './logs/filters';
import { RouteLink } from './navigation/RouteLink';
import { useConsoleRoute } from './navigation/route';
import type { ProjectsClient } from './projects/client';
import { ProjectsClientContext } from './projects/context';
import { ProjectsPage } from './projects/ProjectsPage';
import { TracePage } from './traces/TracePage';
import { Logo } from './ui/Logo';

/** Props for {@link App}. */
export interface AppProps {
  /** The query API client every view reads through. */
  readonly client: QueryClient;
  /** The projects and ingest keys client. */
  readonly projects: ProjectsClient;
}

/**
 * The Spanwake console: log search, the trace waterfall and projects, picked
 * by the URL.
 *
 * @param props - The query and projects clients.
 * @returns The page's root element.
 */
export function App({ client, projects }: AppProps) {
  const [route, navigate] = useConsoleRoute();
  return (
    <QueryClientContext value={client}>
      <ProjectsClientContext value={projects}>
        <div className="sw-console" data-testid="page-console">
          <header className="sw-topbar">
            <Logo />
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
              <RouteLink
                navigate={navigate}
                to={{
                  view: 'projects',
                  orgId: route.view === 'projects' ? route.orgId : null,
                  projectId: null,
                }}
                className={
                  route.view === 'projects' ? 'sw-nav sw-nav--active' : 'sw-nav'
                }
              >
                Projects
              </RouteLink>
            </nav>
          </header>
          <main className="sw-main">
            {route.view === 'projects' ? (
              <ProjectsPage
                orgId={route.orgId}
                projectId={route.projectId}
                navigate={navigate}
              />
            ) : route.view === 'trace' ? (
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
          {import.meta.env.DEV && (
            <footer className="sw-footer" data-testid="console-api">
              API: {appConfig.apiBaseUrl}
            </footer>
          )}
        </div>
      </ProjectsClientContext>
    </QueryClientContext>
  );
}
