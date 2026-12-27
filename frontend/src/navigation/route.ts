/**
 * The console's URL-addressable routes, so a search or a trace can be pasted
 * into a ticket and opened again.
 *
 * @packageDocumentation
 */

import { useCallback, useMemo, useSyncExternalStore } from 'react';
import {
  parseLogSearch,
  writeLogSearch,
  type LogSearchState,
} from '../logs/filters';

const TRACE_ID_PATTERN = /^[0-9a-f]{32}$/;
const SPAN_ID_PATTERN = /^[0-9a-f]{16}$/;

/** One place in the console. */
export type ConsoleRoute =
  | { readonly view: 'logs'; readonly search: LogSearchState }
  | {
      readonly view: 'trace';
      readonly traceId: string;
      readonly spanId: string | null;
      readonly aroundMs: number | null;
    };

/**
 * Reads a route from a URL query string.
 *
 * @param search - The query string, with or without its leading `?`.
 * @returns The route; a missing or invalid trace falls back to the log search.
 */
export function parseRoute(search: string): ConsoleRoute {
  const params = new URLSearchParams(search);
  const traceId = (params.get('trace') ?? '').toLowerCase();
  if (params.get('view') === 'trace' && TRACE_ID_PATTERN.test(traceId)) {
    const spanId = (params.get('span') ?? '').toLowerCase();
    const around = Number(params.get('at'));
    return {
      view: 'trace',
      traceId,
      spanId: SPAN_ID_PATTERN.test(spanId) ? spanId : null,
      aroundMs:
        params.has('at') && Number.isFinite(around) && around > 0
          ? around
          : null,
    };
  }
  return { view: 'logs', search: parseLogSearch(params) };
}

/**
 * Writes a route as a URL query string.
 *
 * @param route - The route.
 * @returns The query string with its leading `?`.
 */
export function routeHref(route: ConsoleRoute): string {
  const params = new URLSearchParams();
  if (route.view === 'trace') {
    params.set('view', 'trace');
    params.set('trace', route.traceId);
    if (route.spanId !== null) {
      params.set('span', route.spanId);
    }
    if (route.aroundMs !== null) {
      params.set('at', String(Math.round(route.aroundMs)));
    }
  } else {
    writeLogSearch(route.search, params);
  }
  const query = params.toString();
  return query === '' ? '?' : `?${query}`;
}

/**
 * Subscribes to back and forward navigation.
 *
 * @param onChange - Called when the location changes.
 * @returns The unsubscribe function.
 */
function subscribe(onChange: () => void): () => void {
  window.addEventListener('popstate', onChange);
  return () => {
    window.removeEventListener('popstate', onChange);
  };
}

/**
 * Reads the current query string.
 *
 * @returns `window.location.search`.
 */
function currentSearch(): string {
  return window.location.search;
}

/**
 * Tracks the console route in the browser URL.
 *
 * @returns The current route and a function that pushes a new one.
 */
export function useConsoleRoute(): readonly [
  ConsoleRoute,
  (route: ConsoleRoute) => void,
] {
  const search = useSyncExternalStore(subscribe, currentSearch);
  const navigate = useCallback((route: ConsoleRoute) => {
    window.history.pushState(
      null,
      '',
      `${window.location.pathname}${routeHref(route)}`
    );
    window.dispatchEvent(new PopStateEvent('popstate'));
  }, []);
  const route = useMemo(() => parseRoute(search), [search]);
  return [route, navigate];
}
