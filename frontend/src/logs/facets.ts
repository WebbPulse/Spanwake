/**
 * The values the log search can offer for each facet.
 *
 * @packageDocumentation
 */

/** Where reading a facet's values is, and the values once read. */
export type FacetOptions =
  | { readonly status: 'no-org' }
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly message: string }
  | {
      readonly status: 'ready';
      readonly values: readonly string[];
      readonly more: boolean;
    };

/** The values each log search facet can take. */
export interface LogFacets {
  /** The services seen. */
  readonly services: FacetOptions;
  /** The environments seen. */
  readonly environments: FacetOptions;
}
