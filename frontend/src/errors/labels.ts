/**
 * The words the error screens use for an error group's state and counts.
 *
 * @packageDocumentation
 */

import { formatCount } from '../format';
import type { ErrorState } from './schemas';

/** What each state is called. */
export const STATE_LABELS: Readonly<Record<ErrorState, string>> = {
  unresolved: 'Unresolved',
  resolved: 'Resolved',
  ignored: 'Ignored',
};

/**
 * Counts something in words.
 *
 * @param count - How many.
 * @param noun - One of them.
 * @returns The count and its noun, such as `2 events`.
 */
export function countOf(count: number, noun: string): string {
  return `${formatCount(count)} ${noun}${count === 1 ? '' : 's'}`;
}

/**
 * Converts an ISO instant to the nanoseconds the console's clocks show.
 *
 * @param instant - The instant.
 * @returns Nanoseconds since the epoch.
 */
export function toUnixNano(instant: string): number {
  return Date.parse(instant) * 1e6;
}
