import { OrgSwitcher, useOrg } from '@webbpulse/tenancy/react';
import { useCallback, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { CREATE_ORG_PATH } from './account/paths';
import type { QueryClient } from './api/client';
import { QueryClientContext } from './api/hooks';
import { CatalogClientContext, type CatalogClient } from './logs/catalog';
import { LogSearchPage } from './logs/LogSearchPage';
import { useConsoleRoute } from './navigation/route';
import { useRouteOrg } from './orgs/useRouteOrg';
import type { ProjectsClient } from './projects/client';
import { ProjectsClientContext } from './projects/context';
import { ProjectsPage } from './projects/ProjectsPage';
import { consoleAreas } from './shell/areas';
import { ConsoleShell } from './shell/ConsoleShell';
import { NotFoundPage } from './shell/NotFoundPage';
import { TraceListPage } from './traces/TraceListPage';
import { TracePage } from './traces/TracePage';
import { ErrorNotice, Loading } from './ui/Status';

/** Props for {@link App}. */
export interface AppProps {
  /** Builds the query API client every view of an org reads through. */
  readonly queryClientFor: (orgId: string) => QueryClient;
  /** The projects and ingest keys client. */
  readonly projects: ProjectsClient;
  /** The catalog client that fills the search pickers. */
  readonly catalog: CatalogClient;
}

/**
 * The Spanwake console: log search, the trace list, the trace waterfall and
 * projects, picked by the URL, in the signed-in user's current org. Switching org starts every
 * view over.
 *
 * @param props - The query client factory and the projects and catalog clients.
 * @returns The page's root element.
 */
export function App({ queryClientFor, projects, catalog }: AppProps) {
  const [route, navigate] = useConsoleRoute();
  const openPage = useNavigate();
  const { org } = useOrg();
  const client = useMemo(
    () => queryClientFor(org.orgId),
    [queryClientFor, org.orgId]
  );
  const areas = useMemo(() => consoleAreas(org.orgId), [org.orgId]);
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
          <ConsoleShell
            areas={areas}
            route={route}
            navigate={navigate}
            actions={
              <OrgSwitcher
                className="sw-org-switcher"
                label="Org"
                createOrgLabel="New org"
                onCreateOrg={() => {
                  void openPage(CREATE_ORG_PATH);
                }}
              />
            }
          >
            {route.view === 'not-found' ? (
              <NotFoundPage navigate={navigate} />
            ) : route.view === 'projects' ? (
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
            ) : (
              <LogSearchPage
                key={org.orgId}
                orgId={org.orgId}
                search={route.search}
                navigate={navigate}
              />
            )}
          </ConsoleShell>
        </CatalogClientContext>
      </ProjectsClientContext>
    </QueryClientContext>
  );
}
