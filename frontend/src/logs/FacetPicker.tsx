/**
 * Picks filter values, such as services, from the values the API has seen.
 *
 * @packageDocumentation
 */

import { Combobox } from '@webbpulse/ui';
import { useId } from 'react';
import { RouteLink } from '../navigation/RouteLink';
import type { ConsoleRoute } from '../navigation/route';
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
  /** The service the values are narrowed to, or null for the whole org. */
  readonly within?: string | null;
  /** The org the values belong to. */
  readonly orgId: string;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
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
  /** The text of a link to Projects that fixes it, or null. */
  readonly projectsLink: string | null;
}

/**
 * Explains why the picker offers nothing, or only part of the list.
 *
 * @param noun - One value's noun.
 * @param options - Where reading the values is.
 * @param within - The service the values are narrowed to, or null.
 * @returns The hint, or null when the full list is on offer.
 */
function facetHint(
  noun: string,
  options: FacetOptions,
  within: string | null
): Hint | null {
  switch (options.status) {
    case 'loading':
      return { text: `Loading ${noun}s…`, error: false, projectsLink: null };
    case 'error':
      return {
        text: `The ${noun} list could not be loaded: ${options.message}`,
        error: true,
        projectsLink: null,
      };
    case 'ready':
      if (options.values.length === 0 && within !== null) {
        return {
          text: `No ${noun}s have been seen in ${within}.`,
          error: false,
          projectsLink: null,
        };
      }
      if (options.values.length === 0) {
        return {
          text: `No ${noun}s have sent telemetry yet.`,
          error: false,
          projectsLink: 'Set up a project',
        };
      }
      return options.more
        ? {
            text: `Only the first ${String(options.values.length)} ${noun}s are listed.`,
            error: false,
            projectsLink: null,
          }
        : null;
  }
}

/**
 * Tells whether a picked value is missing from a catalog that was read in
 * full. While the catalog is unread or cut short, nothing is called unknown.
 *
 * @param value - The picked value.
 * @param options - Where reading the values is.
 * @returns Whether the telemetry the options cover never carried the value.
 */
function isUnknown(value: string, options: FacetOptions): boolean {
  return (
    options.status === 'ready' &&
    !options.more &&
    !options.values.includes(value)
  );
}

/**
 * Shows the picked values as removable chips and offers the catalog's values
 * in a searchable list. A picked value the catalog does not hold, such as one
 * from a pasted link, still applies and is marked as not seen.
 *
 * @param props - The facet, its values and the change handler.
 * @returns The picker.
 */
export function FacetPicker({
  label,
  noun,
  options,
  within = null,
  orgId,
  navigate,
  selected,
  onChange,
}: FacetPickerProps) {
  const hintId = useId();
  const listed = options.status === 'ready' ? options.values : [];
  const hint = facetHint(noun, options, within);
  const full = selected.length >= MAX_FILTER_VALUES;
  const prompt = `Add ${noun}…`;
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
                aria-label={
                  isUnknown(value, options)
                    ? `Remove ${noun} ${value}, not seen in ${within ?? 'this org'}`
                    : `Remove ${noun} ${value}`
                }
                onClick={() => {
                  onChange(selected.filter((entry) => entry !== value));
                }}
              >
                {value}
                {isUnknown(value, options) && (
                  <span className="sw-chip__note">not seen</span>
                )}
                <span aria-hidden="true">×</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <Combobox
        multiple
        label={`Search ${noun}s`}
        aria-label={`Add ${noun}`}
        aria-describedby={hint === null ? undefined : hintId}
        className="sw-picker"
        contentClassName="sw-picker__panel"
        placeholder={prompt}
        renderValue={() => prompt}
        searchPlaceholder={`Search ${noun}s`}
        emptyMessage={`No ${noun} matches.`}
        disabled={listed.length === 0}
        options={listed.map((value) => ({
          value,
          label: value,
          disabled: full && !selected.includes(value),
        }))}
        value={selected}
        onValueChange={onChange}
      />
      {hint !== null && (
        <p
          id={hintId}
          className={
            hint.error
              ? 'sw-facet__hint sw-facet__hint--error'
              : 'sw-facet__hint'
          }
          role={hint.error ? 'alert' : undefined}
        >
          {hint.text}
          {hint.projectsLink !== null && (
            <>
              {' '}
              <RouteLink
                navigate={navigate}
                to={{ view: 'projects', orgId, projectId: null }}
              >
                {hint.projectsLink}
              </RouteLink>
            </>
          )}
        </p>
      )}
    </fieldset>
  );
}
