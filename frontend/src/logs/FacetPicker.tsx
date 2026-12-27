/**
 * Picks filter values, such as services, from the values the API has seen.
 *
 * @packageDocumentation
 */

import type { FacetOptions } from './facets';
import { MAX_FILTER_VALUES } from './filters';

/** Props for {@link FacetPicker}. */
export interface FacetPickerProps {
  /** The heading, such as `Services`. */
  readonly label: string;
  /** One value's noun, such as `service`. */
  readonly noun: string;
  /** The values to pick from. */
  readonly options: FacetOptions;
  /** The values picked. */
  readonly selected: readonly string[];
  /** Replaces the picked values. */
  readonly onChange: (selected: readonly string[]) => void;
}

/** A line under the picker that says why it offers what it does. */
interface Hint {
  /** The text. */
  readonly text: string;
  /** Whether it reports a failure. */
  readonly error: boolean;
}

/**
 * Explains why the picker offers nothing, or only part of the list.
 *
 * @param noun - One value's noun.
 * @param options - Where reading the values is.
 * @returns The hint, or null when the full list is on offer.
 */
function facetHint(noun: string, options: FacetOptions): Hint | null {
  switch (options.status) {
    case 'no-org':
      return {
        text: `Open an org from Projects to list its ${noun}s.`,
        error: false,
      };
    case 'loading':
      return { text: `Loading ${noun}s…`, error: false };
    case 'error':
      return {
        text: `The ${noun} list could not be loaded: ${options.message}`,
        error: true,
      };
    case 'ready':
      if (options.values.length === 0) {
        return { text: `No ${noun}s have sent telemetry yet.`, error: false };
      }
      return options.more
        ? {
            text: `Showing the first ${String(options.values.length)} ${noun}s.`,
            error: false,
          }
        : null;
  }
}

/**
 * Shows the picked values as removable chips and offers the rest in a menu.
 *
 * @param props - The facet, its values and the change handler.
 * @returns The picker.
 */
export function FacetPicker({
  label,
  noun,
  options,
  selected,
  onChange,
}: FacetPickerProps) {
  const listed = options.status === 'ready' ? options.values : [];
  const remaining = listed.filter((option) => !selected.includes(option));
  const hint = facetHint(noun, options);
  const full = selected.length >= MAX_FILTER_VALUES;
  return (
    <fieldset className="sw-facet">
      <legend>{label}</legend>
      {selected.length > 0 && (
        <ul className="sw-chips" aria-label={`Selected ${noun}s`}>
          {selected.map((value) => (
            <li key={value}>
              <button
                type="button"
                className="sw-chip sw-chip--on"
                aria-label={`Remove ${noun} ${value}`}
                onClick={() => {
                  onChange(selected.filter((entry) => entry !== value));
                }}
              >
                {value} ×
              </button>
            </li>
          ))}
        </ul>
      )}
      <select
        aria-label={`Add ${noun}`}
        value=""
        aria-busy={options.status === 'loading'}
        disabled={remaining.length === 0 || full}
        onChange={(event) => {
          const next = remaining.find(
            (option) => option === event.target.value
          );
          if (next !== undefined) {
            onChange([...selected, next]);
          }
        }}
      >
        <option value="">{`Add ${noun}…`}</option>
        {remaining.map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
      {hint !== null && (
        <p
          className={
            hint.error
              ? 'sw-facet__hint sw-facet__hint--error'
              : 'sw-facet__hint'
          }
          role={hint.error ? 'alert' : undefined}
        >
          {hint.text}
        </p>
      )}
    </fieldset>
  );
}
