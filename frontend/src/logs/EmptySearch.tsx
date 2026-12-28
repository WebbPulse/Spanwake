/**
 * An empty search: the ocean print, what happened and one next step.
 *
 * @packageDocumentation
 */

import type { SearchSuggestion } from './filters';

/**
 * Props for {@link EmptySearch}.
 *
 * @template T - The search state.
 */
export interface EmptySearchProps<T> {
  /** Says that nothing matched. */
  readonly message: string;
  /** The search most likely to help, or null when there is none. */
  readonly suggestion: SearchSuggestion<T> | null;
  /** Runs the suggested search. */
  readonly onSearch: (next: T) => void;
}

/**
 * Says that nothing matched and offers the search most likely to help.
 *
 * @param props - The message, the suggestion and the handler that runs it.
 * @returns The empty state.
 */
export function EmptySearch<T>({
  message,
  suggestion,
  onSearch,
}: EmptySearchProps<T>) {
  return (
    <div className="sw-scene">
      <p className="sw-scene__message">{message}</p>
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
