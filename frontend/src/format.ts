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
export function formatUtcTimestamp(unixNano: number): string {
  return new Date(unixNano / 1e6).toISOString().replace('T', ' ');
}

/**
 * Reads one part of a formatted date.
 *
 * @param parts - The parts Intl produced.
 * @param type - The part to read.
 * @returns The part's text, or an empty string when Intl left it out.
 */
function part(
  parts: readonly Intl.DateTimeFormatPart[],
  type: Intl.DateTimeFormatPartTypes
): string {
  return parts.find((entry) => entry.type === type)?.value ?? '';
}

/**
 * Reads how far a time zone's wall clock is ahead of UTC at an instant.
 *
 * @param ms - The instant in milliseconds since the epoch.
 * @param timeZone - The IANA time zone; the browser's own when left out.
 * @returns The offset in milliseconds, positive east of Greenwich.
 */
export function zoneOffsetMs(ms: number, timeZone?: string): number {
  const parts = new Intl.DateTimeFormat('en-US', {
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: 'numeric',
    minute: 'numeric',
    second: 'numeric',
    hourCycle: 'h23',
    ...(timeZone === undefined ? {} : { timeZone }),
  }).formatToParts(new Date(ms));
  const wall = Date.UTC(
    Number(part(parts, 'year')),
    Number(part(parts, 'month')) - 1,
    Number(part(parts, 'day')),
    Number(part(parts, 'hour')),
    Number(part(parts, 'minute')),
    Number(part(parts, 'second'))
  );
  return wall - (ms - (ms % 1000));
}

/**
 * Formats a Unix nanosecond timestamp in a time zone, to the second.
 *
 * @param unixNano - The timestamp in nanoseconds since the epoch.
 * @param timeZone - The IANA time zone; the browser's own when left out.
 * @returns The local time, such as `2026-12-26 06:03:07`.
 */
export function formatLocalTimestamp(
  unixNano: number,
  timeZone?: string
): string {
  const parts = new Intl.DateTimeFormat('en-US', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
    ...(timeZone === undefined ? {} : { timeZone }),
  }).formatToParts(new Date(unixNano / 1e6));
  return `${part(parts, 'year')}-${part(parts, 'month')}-${part(parts, 'day')} ${part(parts, 'hour')}:${part(parts, 'minute')}:${part(parts, 'second')}`;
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
