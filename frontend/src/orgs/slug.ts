/**
 * Org slugs, as the API takes them.
 *
 * @packageDocumentation
 */

/** The longest slug the API accepts. */
const MAX_LENGTH = 40;

/** Matches 3 to 40 lowercase letters, digits and inner hyphens. */
const SLUG_PATTERN = /^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$/;

/**
 * Suggests a slug for an org name.
 *
 * @param name - The org's name.
 * @returns The slug, which may be too short to use for a short name.
 */
export function slugFromName(name: string): string {
  return name
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-/, '')
    .slice(0, MAX_LENGTH)
    .replace(/-$/, '');
}

/**
 * Reports whether the API would accept a slug's form.
 *
 * @param slug - The slug.
 * @returns True for a well-formed slug.
 */
export function isSlug(slug: string): boolean {
  return SLUG_PATTERN.test(slug);
}
