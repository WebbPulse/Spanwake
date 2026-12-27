/**
 * Formatting for timestamps, durations and counts shown in the console.
 *
 * @packageDocumentation
 */

const COUNT_FORMAT = new Intl.NumberFormat('en-US');

/**
 * Formats a count with digit grouping.
 *
 * @param value - The count.
 * @returns The count, such as `12,408`.
 */
export function formatCount(value: number): string {
  return COUNT_FORMAT.format(value);
}

/**
 * Formats a duration in the largest unit that keeps it readable.
 *
 * @param ns - The duration in nanoseconds.
 * @returns The duration, such as `1.24 s`, `38.5 ms`, `120 µs` or `800 ns`.
 */
export function formatDuration(ns: number): string {
  if (ns >= 1e9) {
    return `${(ns / 1e9).toPrecision(3)} s`;
  }
  if (ns >= 1e6) {
    return `${(ns / 1e6).toPrecision(3)} ms`;
  }
  if (ns >= 1e3) {
    return `${(ns / 1e3).toPrecision(3)} µs`;
  }
  return `${Math.round(ns)} ns`;
}

/**
 * Formats a Unix nanosecond timestamp as a UTC instant with milliseconds.
 *
 * @param unixNano - The timestamp in nanoseconds since the epoch.
 * @returns The instant, such as `2026-12-26 14:03:07.412Z`.
 */
export function formatTimestamp(unixNano: number): string {
  return new Date(unixNano / 1e6).toISOString().replace('T', ' ');
}

/**
 * Converts a Unix nanosecond timestamp to milliseconds.
 *
 * @param unixNano - The timestamp in nanoseconds since the epoch.
 * @returns The same instant in milliseconds.
 */
export function nanosToMillis(unixNano: number): number {
  return unixNano / 1e6;
}
