import { OrgSwitcher, useOrg } from '@webbpulse/tenancy/react';
import { useCallback, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { SignOutButton } from './account/AccountScreen';
import { CREATE_ORG_PATH } from './account/paths';
import type { QueryClient } from './api/client';
import { QueryClientContext } from './api/hooks';
import { appConfig } from './config/app';
import type { ErrorGroupsClient } from './errors/client';
import { ErrorGroupsClientContext } from './errors/context';
import { ErrorGroupPage } from './errors/ErrorGroupPage';
import { ErrorListPage } from './errors/ErrorListPage';
import { DEFAULT_ERROR_SEARCH } from './errors/filters';
import { CatalogClientContext, type CatalogClient } from './logs/catalog';
import { LogSearchPage } from './logs/LogSearchPage';
import { DEFAULT_LOG_SEARCH } from './logs/filters';
import { RouteLink } from './navigation/RouteLink';
import { useConsoleRoute } from './navigation/route';
import { useRouteOrg } from './orgs/useRouteOrg';
import type { ProjectsClient } from './projects/client';
import { ProjectsClientContext } from './projects/context';
import { ProjectsPage } from './projects/ProjectsPage';
import { DEFAULT_TRACE_SEARCH } from './traces/filters';
import { TraceListPage } from './traces/TraceListPage';
import { TracePage } from './traces/TracePage';
import { Logo } from './ui/Logo';
import { ErrorNotice, Loading } from './ui/Status';

/** Props for {@link App}. */
export interface AppProps {
  /** Builds the query API client every view of an org reads through. */
  readonly queryClientFor: (orgId: string) => QueryClient;
  /** The projects and ingest keys client. */
  readonly projects: ProjectsClient;
  /** The catalog client that fills the search pickers. */
  readonly catalog: CatalogClient;
  /** The error groups client. */
  readonly errors: ErrorGroupsClient;
}

/**
 * The Spanwake console: log search, the trace list, the trace waterfall, errors
 * and projects, picked by the URL, in the signed-in user's current org.
 * Switching org starts every view over.
 *
 * @param props - The query client factory and the projects, catalog and error
 *   groups clients.
 * @returns The page's root element.
 */
export function App({ queryClientFor, projects, catalog, errors }: AppProps) {
  const [route, navigate] = useConsoleRoute();
  const openPage = useNavigate();
  const { org } = useOrg();
  const client = useMemo(
    () => queryClientFor(org.orgId),
    [queryClientFor, org.orgId]
  );
  const onSwitched = useCallback(
    (orgId: string) => {
      navigate({ view: 'projects', orgId, projectId: null });
    },
    [navigate]
  );
  const routeOrg = useRouteOrg(
    route.view === 'projects' ? route.orgId : null,
    onSwitched
  );
  return (
    <QueryClientContext value={client}>
      <ProjectsClientContext value={projects}>
        <CatalogClientContext value={catalog}>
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
                  to={{ view: 'traces', search: DEFAULT_TRACE_SEARCH }}
                  className={
                    route.view === 'traces' || route.view === 'trace'
                      ? 'sw-nav sw-nav--active'
                      : 'sw-nav'
                  }
                >
                  Traces
                </RouteLink>
                <RouteLink
                  navigate={navigate}
                  to={{ view: 'errors', search: DEFAULT_ERROR_SEARCH }}
                  className={
                    route.view === 'errors' || route.view === 'error'
                      ? 'sw-nav sw-nav--active'
                      : 'sw-nav'
                  }
                >
                  Errors
                </RouteLink>
                <RouteLink
                  navigate={navigate}
                  to={{
                    view: 'projects',
                    orgId: org.orgId,
                    projectId: null,
                  }}
                  className={
                    route.view === 'projects'
                      ? 'sw-nav sw-nav--active'
                      : 'sw-nav'
                  }
                >
                  Projects
                </RouteLink>
              </nav>
              <div className="sw-topbar__end">
                <OrgSwitcher
                  className="sw-org-switcher"
                  label="Org"
                  createOrgLabel="New org"
                  onCreateOrg={() => {
                    void openPage(CREATE_ORG_PATH);
                  }}
                />
                <SignOutButton />
              </div>
            </header>
            <main className="sw-main">
              {route.view === 'projects' ? (
                routeOrg.status === 'open' ? (
                  <ProjectsPage
                    key={routeOrg.orgId}
                    orgId={routeOrg.orgId}
                    projectId={route.projectId}
                    navigate={navigate}
                  />
                ) : routeOrg.status === 'switching' ? (
                  <Loading label="Switching org" />
                ) : (
                  <section data-testid="page-org-not-found">
                    <h2>Not found</h2>
                    <ErrorNotice message="There is no such org, or you are not a member of it." />
                  </section>
                )
              ) : route.view === 'trace' ? (
                <TracePage
                  key={`${org.orgId}:${route.traceId}`}
                  traceId={route.traceId}
                  spanId={route.spanId}
                  aroundMs={route.aroundMs}
                  from={route.from}
                  navigate={navigate}
                />
              ) : route.view === 'traces' ? (
                <TraceListPage
                  key={org.orgId}
                  orgId={org.orgId}
                  search={route.search}
                  navigate={navigate}
                />
              ) : route.view === 'errors' ? (
                <ErrorGroupsClientContext value={errors}>
                  <ErrorListPage
                    key={org.orgId}
                    orgId={org.orgId}
                    search={route.search}
                    navigate={navigate}
                  />
                </ErrorGroupsClientContext>
              ) : route.view === 'error' ? (
                <ErrorGroupsClientContext value={errors}>
                  <ErrorGroupPage
                    key={`${org.orgId}:${route.groupId}`}
                    orgId={org.orgId}
                    groupId={route.groupId}
                    from={route.from}
                    navigate={navigate}
                  />
                </ErrorGroupsClientContext>
              ) : (
                <LogSearchPage
                  key={org.orgId}
                  orgId={org.orgId}
                  search={route.search}
                  navigate={navigate}
                />
              )}
            </main>
            {import.meta.env.DEV && (
              <footer className="sw-footer" data-testid="console-api">
                API: {appConfig.apiBaseUrl}
              </footer>
            )}
          </div>
        </CatalogClientContext>
      </ProjectsClientContext>
    </QueryClientContext>
  );
}
