/**
 * The empty log search: the ocean print, what happened and one next step.
 *
 * @packageDocumentation
 */

import { widenSearch, type LogSearchState } from './filters';

/** Props for {@link EmptySearch}. */
export interface EmptySearchProps {
  /** The search that matched nothing. */
  readonly search: LogSearchState;
  /** Runs the suggested search. */
  readonly onSearch: (next: LogSearchState) => void;
}

/**
 * Says that nothing matched and offers the search most likely to help.
 *
 * @param props - The search and the handler for the suggested one.
 * @returns The empty state.
 */
export function EmptySearch({ search, onSearch }: EmptySearchProps) {
  const suggestion = widenSearch(search);
  return (
    <div className="sw-scene">
      <p className="sw-scene__message">No logs match this search.</p>
      {suggestion !== null && (
        <button
          type="button"
          className="sw-button"
          onClick={() => {
            onSearch(suggestion.search);
          }}
        >
          {suggestion.label}
        </button>
      )}
    </div>
  );
}
