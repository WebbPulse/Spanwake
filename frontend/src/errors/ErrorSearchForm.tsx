/**
 * The error list filter form.
 *
 * @packageDocumentation
 */

import { useId, useState } from 'react';
import { FacetPicker } from '../logs/FacetPicker';
import type { LogFacets } from '../logs/facets';
import type { ConsoleRoute } from '../navigation/route';
import {
  countErrorFilters,
  ERROR_SORTS,
  toErrorSort,
  type ErrorSearchState,
  type ErrorSort,
} from './filters';
import { STATE_LABELS } from './labels';
import { ERROR_STATES, type ErrorState } from './schemas';

/** What each order is called. */
const SORT_LABELS: Readonly<Record<ErrorSort, string>> = {
  last_seen: 'Last seen',
  event_count: 'Most events',
};

/** The states to filter by, with null for every state. */
const STATE_FILTERS: readonly (ErrorState | null)[] = [...ERROR_STATES, null];

/** Props for {@link ErrorSearchForm}. */
export interface ErrorSearchFormProps {
  /** The search the form starts from. Remount the form to reset it. */
  readonly initial: ErrorSearchState;
  /** The services and environments to offer. */
  readonly facets: LogFacets;
  /** The org the facet values belong to. */
  readonly orgId: string;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** Runs the edited search. */
  readonly onSearch: (search: ErrorSearchState) => void;
}

/**
 * Edits the status, service, environment and order of the error list, and
 * applies them on submit. The API filters by one service and one environment,
 * so picking another replaces the first. On a narrow screen the filters fold
 * behind a Filters button that counts the ones in use.
 *
 * @param props - The starting search, the facet values and their org, the
 *   navigator and the submit handler.
 * @returns The form.
 */
export function ErrorSearchForm({
  initial,
  facets,
  orgId,
  navigate,
  onSearch,
}: ErrorSearchFormProps) {
  const [draft, setDraft] = useState(initial);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filtersId = useId();
  const stateName = useId();
  const activeFilters = countErrorFilters(draft);

  /**
   * Changes some of the edited search.
   *
   * @param change - The fields to replace.
   */
  function edit(change: Partial<ErrorSearchState>): void {
    setDraft((current) => ({ ...current, ...change }));
  }

  return (
    <form
      className="sw-search"
      role="search"
      aria-label="Filter errors"
      onSubmit={(event) => {
        event.preventDefault();
        onSearch(draft);
      }}
    >
      <button
        type="button"
        className="sw-button sw-button--plain sw-search__toggle"
        aria-expanded={filtersOpen}
        aria-controls={filtersId}
        onClick={() => {
          setFiltersOpen((open) => !open);
        }}
      >
        Filters{activeFilters > 0 ? ` (${String(activeFilters)})` : ''}
      </button>
      <div
        id={filtersId}
        className={
          filtersOpen
            ? 'sw-search__filters sw-search__filters--open'
            : 'sw-search__filters'
        }
      >
        <fieldset className="sw-search__severities">
          <legend>Status</legend>
          {STATE_FILTERS.map((state) => (
            <label key={state ?? 'all'} className="sw-chip">
              <input
                className="sw-visually-hidden"
                type="radio"
                name={stateName}
                checked={draft.state === state}
                onChange={() => {
                  edit({ state });
                }}
              />
              {state === null ? 'All' : STATE_LABELS[state]}
            </label>
          ))}
        </fieldset>
        <FacetPicker
          label="Service"
          noun="service"
          options={facets.services}
          orgId={orgId}
          navigate={navigate}
          selected={draft.service === null ? [] : [draft.service]}
          onChange={(services) => {
            edit({ service: services.at(-1) ?? null });
          }}
        />
        <FacetPicker
          label="Environment"
          noun="environment"
          options={facets.environments}
          orgId={orgId}
          navigate={navigate}
          selected={draft.environment === null ? [] : [draft.environment]}
          onChange={(environments) => {
            edit({ environment: environments.at(-1) ?? null });
          }}
        />
        <label>
          <span>Sort</span>
          <select
            value={draft.sort}
            onChange={(event) => {
              edit({ sort: toErrorSort(event.target.value) });
            }}
          >
            {ERROR_SORTS.map((sort) => (
              <option key={sort} value={sort}>
                {SORT_LABELS[sort]}
              </option>
            ))}
          </select>
        </label>
      </div>
      <button type="submit" className="sw-button">
        Apply
      </button>
    </form>
  );
}
