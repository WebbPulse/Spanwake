import { describe, expect, it } from 'vitest';
import { DEFAULT_LOG_SEARCH } from '../logs/filters';
import { DEFAULT_TRACE_SEARCH } from '../traces/filters';
import {
  consoleHref,
  parseLocation,
  parseRoute,
  routeHref,
  type ConsoleRoute,
} from './route';

const TRACE = 'ab'.repeat(16);
const SPAN = 'cd'.repeat(8);

describe('console locations', () => {
  it.each([
    ['/nowhere', ''],
    ['/nowhere', '?view=traces'],
    ['/', '?view=nowhere'],
    ['/', '?view='],
  ])('does not find %s%s', (pathname, search) => {
    expect(parseLocation(pathname, search)).toEqual({ view: 'not-found' });
  });

  it('opens the log search at the console’s root', () => {
    expect(parseLocation('/', '')).toEqual({
      view: 'logs',
      search: DEFAULT_LOG_SEARCH,
    });
  });

  it('writes an absolute link, so one from an unknown page works', () => {
    expect(consoleHref({ view: 'logs', search: DEFAULT_LOG_SEARCH })).toBe('/');
    expect(consoleHref({ view: 'traces', search: DEFAULT_TRACE_SEARCH })).toBe(
      '/?view=traces'
    );
  });

  it('stays not found through a round trip', () => {
    expect(parseRoute(routeHref({ view: 'not-found' }))).toEqual({
      view: 'not-found',
    });
  });
});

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
