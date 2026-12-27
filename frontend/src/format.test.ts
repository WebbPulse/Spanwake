import { describe, expect, it } from 'vitest';
import { formatLocalTimestamp, formatUtcTimestamp } from './format';

const INSTANT = Date.parse('2026-12-26T14:03:07.412Z') * 1e6;

describe('formatLocalTimestamp', () => {
  it('shows the time in the given zone to the second', () => {
    expect(formatLocalTimestamp(INSTANT, 'America/Los_Angeles')).toBe(
      '2026-12-26 06:03:07'
    );
  });

  it('uses a 24 hour clock and crosses the date line', () => {
    expect(formatLocalTimestamp(INSTANT, 'Pacific/Auckland')).toBe(
      '2026-12-27 03:03:07'
    );
  });
});

describe('formatUtcTimestamp', () => {
  it('keeps milliseconds and the zone marker', () => {
    expect(formatUtcTimestamp(INSTANT)).toBe('2026-12-26 14:03:07.412Z');
  });
});
