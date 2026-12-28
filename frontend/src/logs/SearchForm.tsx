/**
 * The log search filter form.
 *
 * @packageDocumentation
 */

import { useId, useState, type FormEvent } from 'react';
import { SEVERITIES, type Severity } from '../api/schemas';
import type { ConsoleRoute } from '../navigation/route';
import { FacetPicker } from './FacetPicker';
import type { LogFacets } from './facets';
import {
  RANGE_PRESETS,
  type LogSearchState,
  type RangePreset,
} from './filters';

/** The range select's value while a range dragged on the chart is in use. */
const CUSTOM_RANGE = 'custom';
/** Props for {@link SearchForm}. */
export interface SearchFormProps {
  /** The search the form starts from. Remount the form to reset it. */
  readonly initial: LogSearchState;
  /** The services and environments to offer. */
  readonly facets: LogFacets;
  /** The org the facet values belong to. */
  readonly orgId: string;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** Runs the edited search. */
  readonly onSearch: (search: LogSearchState) => void;
}

/**
 * Edits the text, severities, services, environments and time range of a
 * log search, and runs it on submit. On a narrow screen the filters fold
 * behind a Filters button that counts the ones in use.
 *
 * @param props - The starting search, the facet values and their org, the
 *   navigator and the submit handler.
 * @returns The form.
 */
export function SearchForm({
  initial,
  facets,
  orgId,
  navigate,
  onSearch,
}: SearchFormProps) {
  const [text, setText] = useState(initial.text);
  const [severities, setSeverities] = useState<readonly Severity[]>(
    initial.severities
  );
  const [services, setServices] = useState(initial.services);
  const [environments, setEnvironments] = useState(initial.environments);
  const [range, setRange] = useState<RangePreset>(initial.range);
  const [custom, setCustom] = useState(initial.since !== null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filtersId = useId();
  const activeFilters =
    severities.length + services.length + environments.length;

  /**
   * Submits the edited search.
   *
   * @param event - The form submission.
   */
  function onSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    onSearch({
      text: text.trim(),
      severities,
      services,
      environments,
      range,
      since: custom ? initial.since : null,
      until: custom ? initial.until : null,
    });
  }

  /**
   * Adds or removes one severity band.
   *
   * @param severity - The band to toggle.
   */
  function toggleSeverity(severity: Severity): void {
    setSeverities((current) =>
      current.includes(severity)
        ? current.filter((entry) => entry !== severity)
        : SEVERITIES.filter(
            (entry) => entry === severity || current.includes(entry)
          )
    );
  }

  return (
    <form
      className="sw-search"
      role="search"
      aria-label="Search logs"
      onSubmit={onSubmit}
    >
      <label className="sw-search__text">
        <span>Message contains</span>
        <input
          type="search"
          value={text}
          maxLength={512}
          onChange={(event) => {
            setText(event.target.value);
          }}
        />
      </label>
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
        data-testid="search-filters"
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
          selected={services}
          onChange={setServices}
        />
        <FacetPicker
          label="Environments"
          noun="environment"
          options={facets.environments}
          orgId={orgId}
          navigate={navigate}
          selected={environments}
          onChange={setEnvironments}
        />
        <label>
          <span>Range</span>
          <select
            value={custom ? CUSTOM_RANGE : range}
            onChange={(event) => {
              const next = RANGE_PRESETS.find(
                (preset) => preset === event.target.value
              );
              if (next !== undefined) {
                setRange(next);
                setCustom(false);
              }
            }}
          >
            {initial.since !== null && (
              <option value={CUSTOM_RANGE}>Selected range</option>
            )}
            {RANGE_PRESETS.map((preset) => (
              <option key={preset} value={preset}>
                Last {preset}
              </option>
            ))}
          </select>
        </label>
        <fieldset className="sw-search__severities">
          <legend>Severity</legend>
          {SEVERITIES.map((severity) => (
            <label
              key={severity}
              className={`sw-chip sw-sev sw-sev--${severity.toLowerCase()}`}
            >
              <input
                className="sw-visually-hidden"
                type="checkbox"
                checked={severities.includes(severity)}
                onChange={() => {
                  toggleSeverity(severity);
                }}
              />
              {severity}
            </label>
          ))}
        </fieldset>
      </div>
      <button type="submit" className="sw-button">
        Search
      </button>
    </form>
  );
}
