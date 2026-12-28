/**
 * The areas the console's side navigation lists. Each one is a route that
 * exists, so no entry leads to an empty page.
 *
 * @packageDocumentation
 */

import { DEFAULT_LOG_SEARCH } from '../logs/filters';
import type { ConsoleRoute } from '../navigation/route';
import { DEFAULT_TRACE_SEARCH } from '../traces/filters';

/** One entry in the side navigation. */
export interface ConsoleArea {
  /** The entry's text. */
  readonly label: string;
  /** Where the entry goes. */
  readonly to: ConsoleRoute;
  /** The views that belong to the area, so its entry shows as current. */
  readonly views: readonly ConsoleRoute['view'][];
}

/**
 * Lists the console's areas for an org.
 *
 * @param orgId - The current org.
 * @returns The areas in navigation order.
 */
export function consoleAreas(orgId: string): readonly ConsoleArea[] {
  return [
    {
      label: 'Logs',
      to: { view: 'logs', search: DEFAULT_LOG_SEARCH },
      views: ['logs'],
    },
    {
      label: 'Traces',
      to: { view: 'traces', search: DEFAULT_TRACE_SEARCH },
      views: ['traces', 'trace'],
    },
    {
      label: 'Projects',
      to: { view: 'projects', orgId, projectId: null },
      views: ['projects'],
    },
  ];
}
