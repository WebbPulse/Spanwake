/**
 * The log search filter form.
 *
 * @packageDocumentation
 */

import { useState, type FormEvent } from 'react';
import { SEVERITIES, type Severity } from '../api/schemas';
import {
  RANGE_PRESETS,
  splitList,
  type LogSearchState,
  type RangePreset,
} from './filters';

/** Props for {@link SearchForm}. */
export interface SearchFormProps {
  /** The search the form starts from. Remount the form to reset it. */
  readonly initial: LogSearchState;
  /** Runs the edited search. */
  readonly onSearch: (search: LogSearchState) => void;
}

/**
 * Edits the text, severities, services, environments and time range of a
 * log search, and runs it on submit.
 *
 * @param props - The starting search and the submit handler.
 * @returns The form.
 */
export function SearchForm({ initial, onSearch }: SearchFormProps) {
  const [text, setText] = useState(initial.text);
  const [severities, setSeverities] = useState<readonly Severity[]>(
    initial.severities
  );
  const [services, setServices] = useState(initial.services.join(', '));
  const [environments, setEnvironments] = useState(
    initial.environments.join(', ')
  );
  const [range, setRange] = useState<RangePreset>(initial.range);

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
      services: splitList(services),
      environments: splitList(environments),
      range,
      until: null,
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
      <label>
        <span>Services</span>
        <input
          type="text"
          value={services}
          placeholder="checkout, api"
          onChange={(event) => {
            setServices(event.target.value);
          }}
        />
      </label>
      <label>
        <span>Environments</span>
        <input
          type="text"
          value={environments}
          placeholder="production"
          onChange={(event) => {
            setEnvironments(event.target.value);
          }}
        />
      </label>
      <label>
        <span>Range</span>
        <select
          value={range}
          onChange={(event) => {
            const next = RANGE_PRESETS.find(
              (preset) => preset === event.target.value
            );
            if (next !== undefined) {
              setRange(next);
            }
          }}
        >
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
            className={`sw-sev sw-sev--${severity.toLowerCase()}`}
          >
            <input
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
      <button type="submit" className="sw-button">
        Search
      </button>
    </form>
  );
}
