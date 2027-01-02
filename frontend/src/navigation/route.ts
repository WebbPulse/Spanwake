/**
 * The console's URL-addressable routes, so a search or a trace can be pasted
 * into a ticket and opened again.
 *
 * @packageDocumentation
 */

import { useCallback, useMemo, useSyncExternalStore } from 'react';
import {
  parseErrorSearch,
  writeErrorSearch,
  type ErrorSearchState,
} from '../errors/filters';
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

const GROUP_ID_PATTERN = /^[0-9a-f]{32}$/;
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

/**
 * Builds the route to an event's trace from ids that a tenant's code sent.
 *
 * @param traceId - The trace id, as sent.
 * @param spanId - The span id, as sent.
 * @param aroundMs - When the event happened, in Unix ms.
 * @returns The route, or null when the trace id is not one. A malformed span
 *   id is left out.
 */
export function eventTraceRoute(
  traceId: string,
  spanId: string,
  aroundMs: number
): ConsoleRoute | null {
  return TRACE_ID_PATTERN.test(traceId)
    ? {
        view: 'trace',
        traceId,
        spanId: SPAN_ID_PATTERN.test(spanId) ? spanId : null,
        aroundMs,
        from: null,
      }
    : null;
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
  | { readonly view: 'errors'; readonly search: ErrorSearchState }
  | {
      readonly view: 'error';
      readonly groupId: string;
      readonly from: ErrorSearchState;
    }
  | {
      readonly view: 'projects';
      readonly orgId: string | null;
      readonly projectId: string | null;
    };

/**
 * Reads a route from a URL query string.
 *
 * @param search - The query string, with or without its leading `?`.
 * @returns The route; a missing or invalid trace or error group falls
 *   back to the log search.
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
  if (params.get('view') === 'errors') {
    return { view: 'errors', search: parseErrorSearch(params) };
  }
  const groupId = params.get('group') ?? '';
  if (params.get('view') === 'error' && GROUP_ID_PATTERN.test(groupId)) {
    return {
      view: 'error',
      groupId,
      from: parseErrorSearch(new URLSearchParams(params.get('from') ?? '')),
    };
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
  } else if (route.view === 'errors') {
    params.set('view', 'errors');
    writeErrorSearch(route.search, params);
  } else if (route.view === 'error') {
    params.set('view', 'error');
    params.set('group', route.groupId);
    const from = new URLSearchParams();
    writeErrorSearch(route.from, from);
    if (from.size > 0) {
      params.set('from', from.toString());
    }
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
