/**
 * The shapes the error groups API answers with, decoded at the boundary.
 *
 * @packageDocumentation
 */

import {
  DecodeError,
  array,
  boolean,
  nullable,
  number,
  object,
  oneOf,
  string,
  type Decoder,
} from '../api/decode';

/** What a person has decided about an error group. */
export const ERROR_STATES = ['unresolved', 'resolved', 'ignored'] as const;

/** One of {@link ERROR_STATES}. */
export type ErrorState = (typeof ERROR_STATES)[number];

/** Occurrences of the same error, counted together. */
export interface ErrorGroup {
  /** The group's id. */
  readonly groupId: string;
  /** The error's type and message, as the tenant's code sent them. */
  readonly title: string;
  /** Where the error was raised, or empty when unknown. */
  readonly culprit: string;
  /** What a person has decided about it. */
  readonly state: ErrorState;
  /** How many times it happened. */
  readonly eventCount: number;
  /** When it first happened, as an ISO instant. */
  readonly firstSeen: string;
  /** When it last happened, as an ISO instant. */
  readonly lastSeen: string;
  /** Every service it happened in. */
  readonly services: readonly string[];
  /** Every environment it happened in. */
  readonly environments: readonly string[];
}

/** One page of an org's error groups. */
export interface ErrorGroupPage {
  /** The page's groups. */
  readonly items: readonly ErrorGroup[];
  /** The cursor for the next page, or null at the end. */
  readonly nextCursor: string | null;
  /** How many groups match; the API sends it on the first page only. */
  readonly total: number | null;
  /** Whether more groups match than were counted. */
  readonly totalIsLowerBound: boolean;
}

/** How many times a group happened in one hour. */
export interface HourlyCount {
  /** The hour's start, as an ISO instant. */
  readonly hour: string;
  /** The occurrences in it. */
  readonly count: number;
}

/**
 * Decodes an instant, refusing one the browser cannot read.
 *
 * @param value - The value to decode.
 * @param path - Where it sits in the document.
 * @returns The instant as sent.
 * @throws DecodeError when it is not an ISO instant.
 */
const instant: Decoder<string> = (value, path) => {
  const text = string(value, path);
  if (Number.isNaN(Date.parse(text))) {
    throw new DecodeError(path, 'an instant');
  }
  return text;
};

/** Decodes an error group. */
export const errorGroupDecoder: Decoder<ErrorGroup> = object((field) => ({
  groupId: field('group_id', string),
  title: field('title', string),
  culprit: field('culprit', string),
  state: field('state', oneOf(ERROR_STATES)),
  eventCount: field('event_count', number),
  firstSeen: field('first_seen', instant),
  lastSeen: field('last_seen', instant),
  services: field('services', array(string)),
  environments: field('environments', array(string)),
}));

/** Decodes one page of error groups. */
export const errorGroupPageDecoder: Decoder<ErrorGroupPage> = object(
  (field) => ({
    items: field('items', array(errorGroupDecoder)),
    nextCursor: field('next_cursor', nullable(string)),
    total: field('total', nullable(number)),
    totalIsLowerBound: field('total_is_lower_bound', boolean),
  })
);

/** Decodes a group's hourly counts, oldest first. */
export const hourlyDecoder: Decoder<readonly HourlyCount[]> = object((field) =>
  field(
    'hours',
    array(
      object((hour) => ({
        hour: hour('hour', instant),
        count: hour('count', number),
      }))
    )
  )
);
