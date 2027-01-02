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
  stringRecord,
  type Decoder,
  type FieldReader,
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

/** One call in an event's stack. */
export interface StackFrame {
  /** The module, or empty when unknown. */
  readonly module: string;
  /** The function, or empty when unknown. */
  readonly function: string;
  /** The file, or empty when unknown. */
  readonly filename: string;
  /** The line, or null when unknown. */
  readonly lineno: number | null;
  /** Whether it is the tenant's own code rather than a library's. */
  readonly inApp: boolean;
}

/** One occurrence of an error. Every text in it comes from the tenant. */
export interface ErrorEvent {
  /** When it happened, as an ISO instant. */
  readonly timestamp: string;
  /** The trace it happened in, or empty. */
  readonly traceId: string;
  /** The span it happened in, or empty. */
  readonly spanId: string;
  /** The service it happened in. */
  readonly service: string;
  /** The environment it happened in, or empty. */
  readonly environment: string;
  /** The release it happened in, or empty. */
  readonly release: string;
  /** The error's message. */
  readonly message: string;
  /** The stack trace as the runtime printed it, or empty. */
  readonly stacktrace: string;
  /** The parsed stack, innermost call first; empty when it was not parsed. */
  readonly frames: readonly StackFrame[];
  /** The event's tags. */
  readonly tags: Readonly<Record<string, string>>;
}

/** How a group's events divide over one property's values. */
export interface Breakdown {
  /** The values kept, each with its events. */
  readonly values: readonly {
    readonly value: string;
    readonly count: number;
  }[];
  /** The events with any other value. */
  readonly other: number;
}

/** An error group with its latest event and where its events came from. */
export interface ErrorGroupDetail extends ErrorGroup {
  /** The latest event. */
  readonly sample: ErrorEvent;
  /** Its events per release. */
  readonly releases: Breakdown;
  /** Its events per environment. */
  readonly environmentCounts: Breakdown;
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

/**
 * Reads the fields a group has wherever the API returns it.
 *
 * @param field - Reads one field of the group.
 * @returns The group.
 */
const groupFields = (field: FieldReader): ErrorGroup => ({
  groupId: field('group_id', string),
  title: field('title', string),
  culprit: field('culprit', string),
  state: field('state', oneOf(ERROR_STATES)),
  eventCount: field('event_count', number),
  firstSeen: field('first_seen', instant),
  lastSeen: field('last_seen', instant),
  services: field('services', array(string)),
  environments: field('environments', array(string)),
});

/** Decodes an error group. */
export const errorGroupDecoder: Decoder<ErrorGroup> = object(groupFields);

const frameDecoder: Decoder<StackFrame> = object((field) => ({
  module: field('module', string),
  function: field('function', string),
  filename: field('filename', string),
  lineno: field('lineno', nullable(number)),
  inApp: field('in_app', boolean),
}));

const eventDecoder: Decoder<ErrorEvent> = object((field) => ({
  timestamp: field('timestamp', instant),
  traceId: field('trace_id', string),
  spanId: field('span_id', string),
  service: field('service', string),
  environment: field('environment', string),
  release: field('release', string),
  message: field('message', string),
  stacktrace: field('stacktrace', string),
  frames: field('frames', array(frameDecoder)),
  tags: field('tags', stringRecord),
}));

const breakdownDecoder: Decoder<Breakdown> = object((field) => ({
  values: field(
    'values',
    array(
      object((entry) => ({
        value: entry('value', string),
        count: entry('count', number),
      }))
    )
  ),
  other: field('other', number),
}));

/** Decodes an error group with its latest event and breakdowns. */
export const errorGroupDetailDecoder: Decoder<ErrorGroupDetail> = object(
  (field) => ({
    ...groupFields(field),
    sample: field('sample', eventDecoder),
    releases: field('release_counts', breakdownDecoder),
    environmentCounts: field('environment_counts', breakdownDecoder),
  })
);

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
