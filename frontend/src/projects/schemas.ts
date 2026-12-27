/**
 * The shapes the projects and ingest key API answers with, decoded at the
 * boundary.
 *
 * @packageDocumentation
 */

import {
  array,
  nullable,
  number,
  object,
  oneOf,
  string,
  type Decoder,
  type FieldReader,
} from '../api/decode';

/** A project as the API lists it. */
export interface Project {
  /** The project's id. */
  readonly projectId: string;
  /** Its display name. */
  readonly name: string;
  /** The numeric id the Sentry DSN carries. */
  readonly sentryProjectId: number;
  /** Its daily ingest cap in bytes, or null for the plan default. */
  readonly dailyQuotaBytes: number | null;
  /** When it was created, as ISO-8601. */
  readonly createdAt: string;
  /** The base URL OpenTelemetry exporters send to. */
  readonly otlpEndpoint: string;
  /** The Sentry DSN with `{public_key}` where a key goes. */
  readonly dsnTemplate: string;
}

/** The shapes a plaintext key can take. */
export const KEY_FORMATS = ['prefixed', 'hex32'] as const;

/** One of {@link KEY_FORMATS}. */
export type KeyFormat = (typeof KEY_FORMATS)[number];

/** An ingest key as a listing shows it, never with its secret. */
export interface IngestKey {
  /** The id to revoke or rotate it by. */
  readonly keyId: string;
  /** Its label. */
  readonly name: string;
  /** The clear-text fragment that tells two keys apart. */
  readonly prefix: string;
  /** The plaintext's shape. */
  readonly keyFormat: KeyFormat;
  /** The scopes it was minted with. */
  readonly scopes: readonly string[];
  /** When it was minted, as ISO-8601. */
  readonly createdAt: string;
  /** When it stops working, or null. */
  readonly expiresAt: string | null;
  /** When it last authenticated, or empty. */
  readonly lastUsedAt: string;
  /** When it was revoked, or empty. */
  readonly revokedAt: string;
}

/** A key at the one moment its plaintext is shown. */
export interface MintedKey extends IngestKey {
  /** The plaintext key, returned once and never again. */
  readonly secret: string;
}

/**
 * One page of a cursor listing.
 *
 * @template T - The item type.
 */
export interface CursorPage<T> {
  /** The page's items. */
  readonly items: readonly T[];
  /** The cursor for the next page, or null at the end. */
  readonly nextCursor: string | null;
}

/** Decodes a project. */
export const projectDecoder: Decoder<Project> = object((field) => ({
  projectId: field('project_id', string),
  name: field('name', string),
  sentryProjectId: field('sentry_project_id', number),
  dailyQuotaBytes: field('daily_quota_bytes', nullable(number)),
  createdAt: field('created_at', string),
  otlpEndpoint: field('otlp_endpoint', string),
  dsnTemplate: field('dsn_template', string),
}));

/**
 * Reads the fields every key view carries.
 *
 * @param field - The field reader of the object being decoded.
 * @returns The key.
 */
function readKey(field: FieldReader): IngestKey {
  return {
    keyId: field('key_id', string),
    name: field('name', string),
    prefix: field('prefix', string),
    keyFormat: field('key_format', oneOf(KEY_FORMATS)),
    scopes: field('scopes', array(string)),
    createdAt: field('created_at', string),
    expiresAt: field('expires_at', nullable(string)),
    lastUsedAt: field('last_used_at', string),
    revokedAt: field('revoked_at', string),
  };
}

/** Decodes a listed key. */
export const ingestKeyDecoder: Decoder<IngestKey> = object(readKey);

/** Decodes a key just minted or rotated, with its secret. */
export const mintedKeyDecoder: Decoder<MintedKey> = object((field) => ({
  ...readKey(field),
  secret: field('secret', string),
}));

/**
 * Builds a decoder for one page of a cursor listing.
 *
 * @param item - The decoder for one item.
 * @returns The page decoder.
 */
export function cursorPageDecoder<T>(item: Decoder<T>): Decoder<CursorPage<T>> {
  return object((field) => ({
    items: field('items', array(item)),
    nextCursor: field('next_cursor', nullable(string)),
  }));
}
