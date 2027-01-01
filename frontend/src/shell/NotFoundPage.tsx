/**
 * The page for a console URL that names nothing.
 *
 * @packageDocumentation
 */

import { DEFAULT_LOG_SEARCH } from '../logs/filters';
import { RouteLink } from '../navigation/RouteLink';
import type { ConsoleRoute } from '../navigation/route';

/** Props for {@link NotFoundPage}. */
export interface NotFoundPageProps {
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Says the page does not exist and links to the console's first page.
 *
 * @param props - The navigator.
 * @returns The page.
 */
export function NotFoundPage({ navigate }: NotFoundPageProps) {
  return (
    <section data-testid="page-not-found">
      <h2>Page not found</h2>
      <p>There is no page at this address.</p>
      <p>
        <RouteLink
          navigate={navigate}
          to={{ view: 'logs', search: DEFAULT_LOG_SEARCH }}
        >
          Go to logs
        </RouteLink>
      </p>
    </section>
  );
}
