/**
 * The values the log search can offer for each facet.
 *
 * @packageDocumentation
 */

/** The values a facet can take, or null while the API cannot list them. */
export type FacetOptions = readonly string[] | null;

/** The values each log search facet can take. */
export interface LogFacets {
  /** The services seen. */
  readonly services: FacetOptions;
  /** The environments seen. */
  readonly environments: FacetOptions;
}

/** The facets while the API has no route that lists their values. */
export const UNLISTED_FACETS: LogFacets = {
  services: null,
  environments: null,
};
