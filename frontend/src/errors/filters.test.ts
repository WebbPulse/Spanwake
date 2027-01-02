import { describe, expect, it } from 'vitest';
import {
  countErrorFilters,
  DEFAULT_ERROR_SEARCH,
  parseErrorSearch,
  writeErrorSearch,
  type ErrorSearchState,
} from './filters';

/**
 * Writes a search to a fresh query string.
 *
 * @param search - The search.
 * @returns The query string.
 */
function written(search: ErrorSearchState): string {
  const params = new URLSearchParams();
  writeErrorSearch(search, params);
  return params.toString();
}

describe('error filters', () => {
  it('leaves the default search out of the URL', () => {
    expect(written(DEFAULT_ERROR_SEARCH)).toBe('');
    expect(parseErrorSearch(new URLSearchParams())).toEqual(
      DEFAULT_ERROR_SEARCH
    );
  });

  it.each<[string, ErrorSearchState]>([
    [
      'status=resolved&service=checkout&env=production&sort=event_count',
      {
        state: 'resolved',
        service: 'checkout',
        environment: 'production',
        sort: 'event_count',
      },
    ],
    ['status=all', { ...DEFAULT_ERROR_SEARCH, state: null }],
  ])('round-trips %s', (query, search) => {
    expect(written(search)).toBe(query);
    expect(parseErrorSearch(new URLSearchParams(query))).toEqual(search);
  });

  it('falls back to the default for values it does not know', () => {
    expect(
      parseErrorSearch(
        new URLSearchParams('status=open&service=+&env=&sort=oldest')
      )
    ).toEqual(DEFAULT_ERROR_SEARCH);
  });

  it('counts the filters in use, not the order', () => {
    expect(countErrorFilters(DEFAULT_ERROR_SEARCH)).toBe(0);
    expect(
      countErrorFilters({
        state: null,
        service: 'checkout',
        environment: null,
        sort: 'event_count',
      })
    ).toBe(2);
  });
});
