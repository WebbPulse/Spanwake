/**
 * The trace search filter form.
 *
 * @packageDocumentation
 */

import { useId, useState, type FormEvent } from 'react';
import { TRACE_SORTS, type TraceSort } from '../api/client';
import { useOperationFacet } from '../logs/catalog';
import { FacetPicker } from '../logs/FacetPicker';
import type { LogFacets } from '../logs/facets';
import { RANGE_PRESETS, toRange } from '../logs/filters';
import type { ConsoleRoute } from '../navigation/route';
import {
  countTraceFilters,
  durationsInverted,
  MAX_DURATION_MS,
  toDurationMs,
  type TraceSearchState,
} from './filters';

/** What each sort order is called. */
const SORT_LABELS: Readonly<Record<TraceSort, string>> = {
  newest: 'Newest first',
  slowest: 'Slowest first',
};

/** Props for {@link TraceSearchForm}. */
export interface TraceSearchFormProps {
  /** The search the form starts from. Remount the form to reset it. */
  readonly initial: TraceSearchState;
  /** The services and environments to offer. */
  readonly facets: LogFacets;
  /** The org the facet values belong to. */
  readonly orgId: string;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** Runs the edited search. */
  readonly onSearch: (search: TraceSearchState) => void;
}

/**
 * Edits the services, environments, operations, duration range, error filter,
 * time range and order of a trace search, and runs it on submit. Picking one
 * service narrows the operations on offer to that service. On a narrow screen
 * the filters fold behind a Filters button that counts the ones in use.
 *
 * @param props - The starting search, the facet values and their org, the
 *   navigator and the submit handler.
 * @returns The form.
 */
export function TraceSearchForm({
  initial,
  facets,
  orgId,
  navigate,
  onSearch,
}: TraceSearchFormProps) {
  const [draft, setDraft] = useState(initial);
  const [minText, setMinText] = useState(String(initial.minDurationMs ?? ''));
  const [maxText, setMaxText] = useState(String(initial.maxDurationMs ?? ''));
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [refused, setRefused] = useState(false);
  const filtersId = useId();
  const durationErrorId = useId();
  const [onlyService = null, ...otherServices] = draft.services;
  const within = otherServices.length === 0 ? onlyService : null;
  const operations = useOperationFacet(orgId, within);
  const edited: TraceSearchState = {
    ...draft,
    minDurationMs: toDurationMs(minText),
    maxDurationMs: toDurationMs(maxText),
  };
  const activeFilters = countTraceFilters(edited);
  const showDurationError =
    refused && durationsInverted(edited.minDurationMs, edited.maxDurationMs);

  /**
   * Changes some of the edited search.
   *
   * @param change - The fields to replace.
   */
  function edit(change: Partial<TraceSearchState>): void {
    setDraft((current) => ({ ...current, ...change }));
  }

  /**
   * Submits the edited search unless its duration bounds are inverted.
   *
   * @param event - The form submission.
   */
  function onSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    if (durationsInverted(edited.minDurationMs, edited.maxDurationMs)) {
      setRefused(true);
      setFiltersOpen(true);
      return;
    }
    onSearch(edited);
  }

  return (
    <form
      className="sw-search"
      role="search"
      aria-label="Search traces"
      onSubmit={onSubmit}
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
        <FacetPicker
          label="Services"
          noun="service"
          options={facets.services}
          orgId={orgId}
          navigate={navigate}
          selected={draft.services}
          onChange={(services) => {
            edit({ services });
          }}
        />
        <FacetPicker
          label="Environments"
          noun="environment"
          options={facets.environments}
          orgId={orgId}
          navigate={navigate}
          selected={draft.environments}
          onChange={(environments) => {
            edit({ environments });
          }}
        />
        <FacetPicker
          label="Operations"
          noun="operation"
          options={operations}
          within={within}
          orgId={orgId}
          navigate={navigate}
          selected={draft.operations}
          onChange={(next) => {
            edit({ operations: next });
          }}
        />
        <label>
          <span>Min duration (ms)</span>
          <input
            type="number"
            min={0}
            max={MAX_DURATION_MS}
            step="any"
            value={minText}
            aria-invalid={showDurationError}
            aria-describedby={showDurationError ? durationErrorId : undefined}
            onChange={(event) => {
              setMinText(event.target.value);
            }}
          />
        </label>
        <label>
          <span>Max duration (ms)</span>
          <input
            type="number"
            min={0}
            max={MAX_DURATION_MS}
            step="any"
            value={maxText}
            aria-invalid={showDurationError}
            aria-describedby={showDurationError ? durationErrorId : undefined}
            onChange={(event) => {
              setMaxText(event.target.value);
            }}
          />
        </label>
        {showDurationError && (
          <p
            id={durationErrorId}
            className="sw-facet__hint sw-facet__hint--error"
            role="alert"
          >
            The min duration must not be above the max.
          </p>
        )}
        <fieldset className="sw-search__severities">
          <legend>Status</legend>
          <label className="sw-chip sw-sev sw-sev--error">
            <input
              className="sw-visually-hidden"
              type="checkbox"
              checked={draft.errorsOnly}
              onChange={(event) => {
                edit({ errorsOnly: event.target.checked });
              }}
            />
            Errors only
          </label>
        </fieldset>
        <label>
          <span>Range</span>
          <select
            value={draft.range}
            onChange={(event) => {
              edit({ range: toRange(event.target.value) });
            }}
          >
            {RANGE_PRESETS.map((preset) => (
              <option key={preset} value={preset}>
                Last {preset}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Sort</span>
          <select
            value={draft.sort}
            onChange={(event) => {
              const sort = TRACE_SORTS.find(
                (entry) => entry === event.target.value
              );
              if (sort !== undefined) {
                edit({ sort });
              }
            }}
          >
            {TRACE_SORTS.map((sort) => (
              <option key={sort} value={sort}>
                {SORT_LABELS[sort]}
              </option>
            ))}
          </select>
        </label>
      </div>
      <button type="submit" className="sw-button">
        Search
      </button>
    </form>
  );
}
