/**
 * The errors page: filters and the matching error groups, with bulk resolve
 * and ignore.
 *
 * @packageDocumentation
 */

import { useLogFacets } from '../logs/catalog';
import { routeHref, type ConsoleRoute } from '../navigation/route';
import { RequestError } from '../ui/RequestError';
import { Loading } from '../ui/Status';
import { ErrorResults } from './ErrorResults';
import { ErrorSearchForm } from './ErrorSearchForm';
import type { ErrorSearchState } from './filters';
import { useErrorGroups } from './useErrorGroups';

/** Props for {@link ErrorListPage}. */
export interface ErrorListPageProps {
  /** The search the URL names. */
  readonly search: ErrorSearchState;
  /** The org whose errors to list. */
  readonly orgId: string;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Lists the error groups that match the URL's filters. A new search starts
 * the list and its selection over.
 *
 * @param props - The search, org and navigator.
 * @returns The page.
 */
export function ErrorListPage({ search, orgId, navigate }: ErrorListPageProps) {
  const facets = useLogFacets(orgId);
  const searchKey = routeHref({ view: 'errors', search });
  return (
    <section
      className="sw-page"
      aria-labelledby="errors-heading"
      data-testid="page-errors"
    >
      <header className="sw-page__header">
        <h2 id="errors-heading">Errors</h2>
      </header>
      <ErrorSearchForm
        key={`form:${searchKey}`}
        initial={search}
        facets={facets}
        orgId={orgId}
        navigate={navigate}
        onSearch={(next) => {
          navigate({ view: 'errors', search: next });
        }}
      />
      <ErrorList
        key={`list:${searchKey}`}
        search={search}
        orgId={orgId}
        navigate={navigate}
      />
    </section>
  );
}

/**
 * Reads the groups that match a search and shows where that read is.
 *
 * @param props - The search, org and navigator.
 * @returns The list, or its loading or failed state.
 */
function ErrorList({ search, orgId, navigate }: ErrorListPageProps) {
  const { state, loadMore, replace } = useErrorGroups(orgId, search);
  switch (state.status) {
    case 'loading':
      return <Loading label="Loading errors" />;
    case 'error':
      return <RequestError failure={state.failure} onRetry={state.retry} />;
    case 'ready':
      return (
        <ErrorResults
          loaded={state}
          search={search}
          orgId={orgId}
          navigate={navigate}
          loadMore={loadMore}
          onChanged={replace}
        />
      );
  }
}
