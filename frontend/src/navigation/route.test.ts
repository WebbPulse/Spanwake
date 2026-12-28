import { describe, expect, it } from 'vitest';
import { DEFAULT_ERROR_SEARCH } from '../errors/filters';
import { DEFAULT_LOG_SEARCH } from '../logs/filters';
import { DEFAULT_TRACE_SEARCH } from '../traces/filters';
import {
  eventTraceRoute,
  parseRoute,
  routeHref,
  type ConsoleRoute,
} from './route';

const TRACE = 'ab'.repeat(16);
const SPAN = 'cd'.repeat(8);

describe('console routes', () => {
  it('round-trips a trace route', () => {
    const route: ConsoleRoute = {
      view: 'trace',
      traceId: TRACE,
      spanId: SPAN,
      aroundMs: 1_766_750_400_000,
      from: null,
    };

    expect(parseRoute(routeHref(route))).toEqual(route);
  });

  it.each([
    DEFAULT_TRACE_SEARCH,
    {
      ...DEFAULT_TRACE_SEARCH,
      services: ['checkout', 'cart'],
      operations: ['a&b=c, d'],
      errorsOnly: true,
    },
  ])('round-trips the search a trace was opened from', (from) => {
    const route: ConsoleRoute = {
      view: 'trace',
      traceId: TRACE,
      spanId: SPAN,
      aroundMs: null,
      from,
    };

    expect(parseRoute(routeHref(route))).toEqual(route);
  });

  it('round-trips a log search route', () => {
    const route: ConsoleRoute = {
      view: 'logs',
      search: { ...DEFAULT_LOG_SEARCH, text: 'boom', range: '6h' },
    };

    expect(routeHref(route)).toBe('?q=boom&range=6h');
    expect(parseRoute(routeHref(route))).toEqual(route);
  });

  it('round-trips a trace search route, commas in operations included', () => {
    const route: ConsoleRoute = {
      view: 'traces',
      search: {
        services: ['checkout', 'cart'],
        environments: ['production'],
        operations: ['sum(a, b)', 'GET /cart'],
        minDurationMs: 1.5,
        maxDurationMs: 200,
        errorsOnly: true,
        sort: 'slowest',
        range: '6h',
        until: '2026-12-26T12:00:00.000Z',
      },
    };

    expect(parseRoute(routeHref(route))).toEqual(route);
    expect(routeHref({ view: 'traces', search: DEFAULT_TRACE_SEARCH })).toBe(
      '?view=traces'
    );
  });

  it.each([
    'min=-1&max=soon',
    'min=20&max=10',
    'max=1e300',
    'errors=yes&sort=oldest&range=2y&until=never&op=',
  ])('drops the invalid trace filters in %s', (query) => {
    expect(parseRoute(`?view=traces&${query}`)).toEqual({
      view: 'traces',
      search: DEFAULT_TRACE_SEARCH,
    });
  });

  it('falls back to the log search for an invalid trace id, and drops a bad span', () => {
    expect(parseRoute('?view=trace&trace=nope')).toEqual({
      view: 'logs',
      search: DEFAULT_LOG_SEARCH,
    });
    expect(
      parseRoute(`?view=trace&trace=${TRACE.toUpperCase()}&span=zz&at=-4`)
    ).toEqual({
      view: 'trace',
      traceId: TRACE,
      spanId: null,
      aroundMs: null,
      from: null,
    });
  });

  it('round-trips an errors route', () => {
    const route: ConsoleRoute = {
      view: 'errors',
      search: { ...DEFAULT_ERROR_SEARCH, state: null, service: 'checkout' },
    };

    expect(routeHref(route)).toBe('?view=errors&status=all&service=checkout');
    expect(parseRoute(routeHref(route))).toEqual(route);
  });

  it('round-trips an error with the search it was opened from', () => {
    const groupId = '1'.repeat(32);
    const route: ConsoleRoute = {
      view: 'error',
      groupId,
      from: { ...DEFAULT_ERROR_SEARCH, state: null, service: 'a&b=c' },
    };

    expect(parseRoute(routeHref(route))).toEqual(route);
    expect(routeHref({ ...route, from: DEFAULT_ERROR_SEARCH })).toBe(
      `?view=error&group=${groupId}`
    );
  });

  it('refuses a malformed error group id', () => {
    expect(parseRoute('?view=error&group=../admin').view).toBe('logs');
  });

  it('links an event to its trace only by well-formed ids', () => {
    const traceId = 'a'.repeat(32);
    const spanId = '2'.repeat(16);

    expect(eventTraceRoute(traceId, spanId, 5)).toEqual({
      view: 'trace',
      traceId,
      spanId,
      aroundMs: 5,
      from: null,
    });
    expect(eventTraceRoute(traceId, 'x&view=logs', 5)).toMatchObject({
      spanId: null,
    });
    expect(eventTraceRoute('', '', 5)).toBeNull();
    expect(eventTraceRoute('javascript:alert(1)', spanId, 5)).toBeNull();
    expect(eventTraceRoute(`${traceId}\n`, spanId, 5)).toBeNull();
  });

  it('round-trips a projects route and drops a malformed org or project', () => {
    const route: ConsoleRoute = {
      view: 'projects',
      orgId: 'org_01',
      projectId: 'prj_01',
    };

    expect(routeHref(route)).toBe('?view=projects&org=org_01&project=prj_01');
    expect(parseRoute(routeHref(route))).toEqual(route);
    expect(parseRoute('?view=projects&org=a%2Fb&project=prj_01')).toEqual({
      view: 'projects',
      orgId: null,
      projectId: null,
    });
  });
});
