import { describe, expect, it } from 'vitest';
import { DEFAULT_LOG_SEARCH } from '../logs/filters';
import { parseRoute, routeHref, type ConsoleRoute } from './route';

const TRACE = 'ab'.repeat(16);
const SPAN = 'cd'.repeat(8);

describe('console routes', () => {
  it('round-trips a trace route', () => {
    const route: ConsoleRoute = {
      view: 'trace',
      traceId: TRACE,
      spanId: SPAN,
      aroundMs: 1_766_750_400_000,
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
