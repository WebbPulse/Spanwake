/**
 * A timestamp shown in local time with its exact UTC instant on hover.
 *
 * @packageDocumentation
 */

import { formatLocalTimestamp, formatUtcTimestamp } from '../format';

/** Props for {@link Timestamp}. */
export interface TimestampProps {
  /** The instant in nanoseconds since the epoch. */
  readonly unixNano: number;
  /** A class for the element. */
  readonly className?: string;
}

/**
 * Shows an instant in the viewer's time zone to the second, with the full UTC
 * instant as its tooltip and machine-readable value.
 *
 * @param props - The instant and an optional class.
 * @returns The time element.
 */
export function Timestamp({ unixNano, className }: TimestampProps) {
  const utc = formatUtcTimestamp(unixNano);
  return (
    <time
      className={className}
      dateTime={new Date(unixNano / 1e6).toISOString()}
      title={utc}
    >
      {formatLocalTimestamp(unixNano)}
    </time>
  );
}
