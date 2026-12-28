import { OrgSwitcher, useOrg } from '@webbpulse/tenancy/react';
import type { OrgSummary } from '@webbpulse/tenancy';
import { useCallback, useLayoutEffect, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { CREATE_ORG_PATH } from './account/paths';
import type { QueryClient } from './api/client';
import { QueryClientContext } from './api/hooks';
import { CatalogClientContext, type CatalogClient } from './logs/catalog';
import { LogSearchPage } from './logs/LogSearchPage';
import { OrgSlugContext } from './navigation/orgSlug';
import {
  openConsoleRoute,
  useConsoleLocation,
  type ConsoleRoute,
} from './navigation/route';
import { useRouteOrg } from './orgs/useRouteOrg';
import type { ProjectsClient } from './projects/client';
import { ProjectsClientContext } from './projects/context';
import { ProjectsPage } from './projects/ProjectsPage';
import { CONSOLE_AREAS } from './shell/areas';
import { ConsoleShell } from './shell/ConsoleShell';
import { NotFoundPage } from './shell/NotFoundPage';
import { DEFAULT_TRACE_SEARCH } from './traces/filters';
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
 * The Spanwake console: the shell around the view the URL names, in the org the
 * URL names. No view is mounted for an org that is not the user's, so nothing
 * is asked about it, and switching org starts every view over.
 *
 * @param props - The query client factory and the projects and catalog clients.
 * @returns The page's root element.
 */
export function App({ queryClientFor, projects, catalog }: AppProps) {
  const { org: named, route } = useConsoleLocation();
  const openPage = useNavigate();
  const { org } = useOrg();
  const { orgId, slug } = org;
  const client = useMemo(() => queryClientFor(orgId), [queryClientFor, orgId]);
  const navigate = useCallback(
    (to: ConsoleRoute) => {
      openConsoleRoute(slug, to);
    },
    [slug]
  );
  const onSwitched = useCallback(
    (next: OrgSummary) => {
      openConsoleRoute(next.slug, routeInAnotherOrg(route));
    },
    [route]
  );
  const status = useRouteOrg(named, onSwitched);
  const unnamed = named?.by !== 'slug' && route.view !== 'not-found';
  const openedOrg = status === 'open' && !unnamed;

  useLayoutEffect(() => {
    if (unnamed && status === 'open') {
      openConsoleRoute(slug, route, { replace: true });
    }
  }, [route, slug, status, unnamed]);

  return (
    <OrgSlugContext value={slug}>
      <QueryClientContext value={client}>
        <ProjectsClientContext value={projects}>
          <CatalogClientContext value={catalog}>
            <ConsoleShell
              areas={CONSOLE_AREAS}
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
              {openedOrg ? (
                <ConsoleView
                  key={orgId}
                  orgId={orgId}
                  route={route}
                  navigate={navigate}
                />
              ) : status !== 'not-found' ? (
                <Loading label="Opening the org" />
              ) : (
                <section data-testid="page-org-not-found">
                  <h2>Not found</h2>
                  <ErrorNotice message="There is no such org, or you are not a member of it." />
                </section>
              )}
            </ConsoleShell>
          </CatalogClientContext>
        </ProjectsClientContext>
      </QueryClientContext>
    </OrgSlugContext>
  );
}

/**
 * Carries a route over to another org. A project or a trace belongs to one org,
 * so those go to the list they came from; a search is kept.
 *
 * @param route - The route on screen when the org changed.
 * @returns The route to open in the new org.
 */
function routeInAnotherOrg(route: ConsoleRoute): ConsoleRoute {
  if (route.view === 'projects') {
    return { view: 'projects', projectId: null };
  }
  if (route.view === 'trace') {
    return { view: 'traces', search: route.from ?? DEFAULT_TRACE_SEARCH };
  }
  return route;
}

/** Props for {@link ConsoleView}. */
interface ConsoleViewProps {
  /** The org to show. */
  readonly orgId: string;
  /** The route on screen. */
  readonly route: ConsoleRoute;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Picks the view a route names.
 *
 * @param props - The org, the route and the navigator.
 * @returns The view.
 */
function ConsoleView({ orgId, route, navigate }: ConsoleViewProps) {
  switch (route.view) {
    case 'not-found':
      return <NotFoundPage navigate={navigate} />;
    case 'projects':
      return (
        <ProjectsPage
          orgId={orgId}
          projectId={route.projectId}
          navigate={navigate}
        />
      );
    case 'trace':
      return (
        <TracePage
          key={route.traceId}
          traceId={route.traceId}
          spanId={route.spanId}
          aroundMs={route.aroundMs}
          from={route.from}
          navigate={navigate}
        />
      );
    case 'traces':
      return (
        <TraceListPage
          orgId={orgId}
          search={route.search}
          navigate={navigate}
        />
      );
    case 'logs':
      return (
        <LogSearchPage
          orgId={orgId}
          search={route.search}
          navigate={navigate}
        />
      );
  }
}
