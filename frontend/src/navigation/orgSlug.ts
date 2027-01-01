/**
 * The org that console links point into.
 *
 * @packageDocumentation
 */

import { createContext } from 'react';

/** The current org's slug, or null outside an org. */
export const OrgSlugContext = createContext<string | null>(null);
