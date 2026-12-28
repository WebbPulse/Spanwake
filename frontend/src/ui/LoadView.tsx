/**
 * The one view that decides whether a read shows its loading, error, empty or
 * loaded state, so empty text can never stand in for data still on its way.
 *
 * @packageDocumentation
 */

import { useLoadState } from '@webbpulse/api-client/react';
import type { ReactNode } from 'react';
import type { LoadViewSource } from './loadSource';
import { RequestError } from './RequestError';
import { Loading } from './Status';

/** Props for {@link LoadView}. */
export interface LoadViewProps<D> {
  /** The read to show. */
  readonly source: LoadViewSource<D>;
  /** What is loading, read by assistive technology. */
  readonly label: string;
  /** What to show once the read settles with nothing in it. */
  readonly empty?: ReactNode;
  /** Whether a value is empty. An empty array is, when this is left out. */
  readonly isEmpty?: (data: D) => boolean;
  /** Draws the loaded value. */
  readonly children: (data: D) => ReactNode;
}

/**
 * Shows a read's current state. The first moments of a wait hold the space
 * without drawing anything, so a fast answer does not flash a skeleton.
 *
 * @param props - The read, its label, its empty view and its loaded view.
 * @returns The view for the state.
 */
export function LoadView<D>({
  source,
  label,
  empty = null,
  isEmpty,
  children,
}: LoadViewProps<D>): ReactNode {
  const { isPending, data, failure, retry } = source;
  const state = useLoadState<D>(
    { isPending, isError: failure !== null, data, error: failure },
    isEmpty === undefined ? {} : { isEmpty }
  );
  switch (state.status) {
    case 'idle-pending':
      return <div className="sw-load-reserved" aria-hidden="true" />;
    case 'loading':
      return <Loading label={label} />;
    case 'error':
      return failure === null ? null : (
        <RequestError failure={failure} onRetry={retry} />
      );
    case 'empty':
      return empty;
    case 'ready':
      return children(state.data);
  }
}
