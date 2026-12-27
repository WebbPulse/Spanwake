/**
 * Renders Sentry DSNs from a project's template, and masks keys for display
 * after their one-time reveal.
 *
 * @packageDocumentation
 */

import type { IngestKey } from './schemas';

/** Where the key goes in a project's DSN template. */
export const PUBLIC_KEY_PLACEHOLDER = '{public_key}';

const MASK = '••••••••';

/**
 * Renders the DSN for one key.
 *
 * @param template - The project's DSN template.
 * @param publicKey - The plaintext hex key.
 * @returns The DSN a Sentry SDK is configured with.
 */
export function renderDsn(template: string, publicKey: string): string {
  return template.replace(PUBLIC_KEY_PLACEHOLDER, publicKey);
}

/**
 * Masks a key so only its listed prefix shows.
 *
 * @param key - The listed key.
 * @returns The prefix followed by a mask.
 */
export function maskKey(key: Pick<IngestKey, 'prefix'>): string {
  return `${key.prefix}${MASK}`;
}

/**
 * Renders a DSN for a listed key with the key masked.
 *
 * @param template - The project's DSN template.
 * @param key - The listed key.
 * @returns The DSN with only the key's prefix visible.
 */
export function maskedDsn(
  template: string,
  key: Pick<IngestKey, 'prefix'>
): string {
  return renderDsn(template, maskKey(key));
}

/**
 * Tells whether a key can sit in a Sentry DSN, which only takes hex keys.
 *
 * @param key - The key.
 * @returns True for a hex key.
 */
export function servesDsn(key: Pick<IngestKey, 'keyFormat'>): boolean {
  return key.keyFormat === 'hex32';
}
