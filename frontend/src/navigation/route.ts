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
import {
  parseTraceSearch,
  writeTraceSearch,
  type TraceSearchState,
} from '../traces/filters';

const TRACE_ID_PATTERN = /^[0-9a-f]{32}$/;
const SPAN_ID_PATTERN = /^[0-9a-f]{16}$/;
const RESOURCE_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/**
 * Reads an id parameter, dropping a missing or malformed one.
 *
 * @param params - The query string's parameters.
 * @param name - The parameter.
 * @returns The id, or null.
 */
function idParam(params: URLSearchParams, name: string): string | null {
  const value = params.get(name) ?? '';
  return RESOURCE_ID_PATTERN.test(value) ? value : null;
}

/** One place in the console. */
export type ConsoleRoute =
  | { readonly view: 'logs'; readonly search: LogSearchState }
  | { readonly view: 'traces'; readonly search: TraceSearchState }
  | {
      readonly view: 'trace';
      readonly traceId: string;
      readonly spanId: string | null;
      readonly aroundMs: number | null;
      /** The trace search the trace was opened from, or null. */
      readonly from: TraceSearchState | null;
    }
  | {
      readonly view: 'projects';
      readonly orgId: string | null;
      readonly projectId: string | null;
    }
  | { readonly view: 'not-found' };

/**
 * Reads a route from a URL query string.
 *
 * @param search - The query string, with or without its leading `?`.
 * @returns The route; a missing or invalid trace falls back to the log search,
 *   and a view the console does not have is not found.
 */
export function parseRoute(search: string): ConsoleRoute {
  const params = new URLSearchParams(search);
  if (params.get('view') === 'projects') {
    const orgId = idParam(params, 'org');
    return {
      view: 'projects',
      orgId,
      projectId: orgId === null ? null : idParam(params, 'project'),
    };
  }
  if (params.get('view') === 'traces') {
    return { view: 'traces', search: parseTraceSearch(params) };
  }
  const traceId = (params.get('trace') ?? '').toLowerCase();
  if (params.get('view') === 'trace' && TRACE_ID_PATTERN.test(traceId)) {
    const spanId = (params.get('span') ?? '').toLowerCase();
    const around = Number(params.get('at'));
    const from = params.get('from');
    return {
      view: 'trace',
      traceId,
      spanId: SPAN_ID_PATTERN.test(spanId) ? spanId : null,
      aroundMs:
        params.has('at') && Number.isFinite(around) && around > 0
          ? around
          : null,
      from: from === null ? null : parseTraceSearch(new URLSearchParams(from)),
    };
  }
  const view = params.get('view');
  if (view !== null && view !== 'logs' && view !== 'trace') {
    return { view: 'not-found' };
  }
  return { view: 'logs', search: parseLogSearch(params) };
}

/** The path every console view sits on. */
const CONSOLE_PATH = '/';

/**
 * Reads the console route at a location.
 *
 * @param pathname - The location's path.
 * @param search - The location's query string.
 * @returns The route, or not found for a path the console does not serve.
 */
export function parseLocation(pathname: string, search: string): ConsoleRoute {
  return pathname === CONSOLE_PATH ? parseRoute(search) : { view: 'not-found' };
}

/**
 * Writes a route as a URL query string.
 *
 * @param route - The route.
 * @returns The query string with its leading `?`.
 */
export function routeHref(route: ConsoleRoute): string {
  const params = new URLSearchParams();
  if (route.view === 'projects') {
    params.set('view', 'projects');
    if (route.orgId !== null) {
      params.set('org', route.orgId);
      if (route.projectId !== null) {
        params.set('project', route.projectId);
      }
    }
  } else if (route.view === 'traces') {
    params.set('view', 'traces');
    writeTraceSearch(route.search, params);
  } else if (route.view === 'trace') {
    params.set('view', 'trace');
    params.set('trace', route.traceId);
    if (route.spanId !== null) {
      params.set('span', route.spanId);
    }
    if (route.aroundMs !== null) {
      params.set('at', String(Math.round(route.aroundMs)));
    }
    if (route.from !== null) {
      const from = new URLSearchParams();
      writeTraceSearch(route.from, from);
      params.set('from', from.toString());
    }
  } else if (route.view === 'not-found') {
    params.set('view', 'not-found');
  } else {
    writeLogSearch(route.search, params);
  }
  const query = params.toString();
  return query === '' ? '?' : `?${query}`;
}

/**
 * Writes a route as an absolute path, so a link works from any page.
 *
 * @param route - The route.
 * @returns The path and query string.
 */
export function consoleHref(route: ConsoleRoute): string {
  const query = routeHref(route);
  return query === '?' ? CONSOLE_PATH : `${CONSOLE_PATH}${query}`;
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
 * Reads the current path.
 *
 * @returns `window.location.pathname`.
 */
function currentPathname(): string {
  return window.location.pathname;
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
  const pathname = useSyncExternalStore(subscribe, currentPathname);
  const search = useSyncExternalStore(subscribe, currentSearch);
  const navigate = useCallback((route: ConsoleRoute) => {
    window.history.pushState(null, '', consoleHref(route));
    window.dispatchEvent(new PopStateEvent('popstate'));
  }, []);
  const route = useMemo(
    () => parseLocation(pathname, search),
    [pathname, search]
  );
  return [route, navigate];
}
