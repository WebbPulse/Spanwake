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

/**
 * Explains why nothing can be added.
 *
 * @param noun - One value's noun.
 * @param options - The values to pick from.
 * @returns The hint, or null when there are values left to add.
 */
function unavailableHint(noun: string, options: FacetOptions): string | null {
  if (options === null) {
    return `The ${noun} list is not available yet.`;
  }
  if (options.length === 0) {
    return `No ${noun}s have sent telemetry yet.`;
  }
  return null;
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
  const remaining = (options ?? []).filter(
    (option) => !selected.includes(option)
  );
  const hint = unavailableHint(noun, options);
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
        disabled={hint !== null || remaining.length === 0 || full}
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
      {hint !== null && <p className="sw-facet__hint">{hint}</p>}
    </fieldset>
  );
}
