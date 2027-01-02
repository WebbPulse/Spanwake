/**
 * An error group's status and the buttons that change it.
 *
 * @packageDocumentation
 */

import { useEffect, useRef, useState } from 'react';
import { useAction } from '../projects/useAction';
import { ErrorNotice } from '../ui/Status';
import { useErrorGroupsClient } from './context';
import { STATE_LABELS } from './labels';
import { ERROR_STATES, type ErrorGroup, type ErrorState } from './schemas';

/** The button that moves a group to each state. */
const ACTIONS: Readonly<Record<ErrorState, string>> = {
  unresolved: 'Reopen',
  resolved: 'Resolve',
  ignored: 'Ignore',
};

/** Props for {@link StatusControls}. */
export interface StatusControlsProps {
  /** The org the group belongs to. */
  readonly orgId: string;
  /** The group. */
  readonly group: ErrorGroup;
  /** Takes in the group once its status changed. */
  readonly onChanged: (group: ErrorGroup) => void;
}

/**
 * Shows a group's status with a button for each other one. What a change did
 * takes focus, because the button that started it is gone or was disabled.
 *
 * @param props - The org, the group and the change handler.
 * @returns The controls.
 */
export function StatusControls({
  orgId,
  group,
  onChanged,
}: StatusControlsProps) {
  const client = useErrorGroupsClient();
  const { pending, error, run } = useAction();
  const [changed, setChanged] = useState<ErrorState | null>(null);
  const outcome = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (changed !== null || error !== null) {
      outcome.current?.focus();
    }
  }, [changed, error]);

  /**
   * Moves the group to a state.
   *
   * @param state - The state.
   */
  function change(state: ErrorState): void {
    setChanged(null);
    run(async (signal) => {
      const next = await client.setState(orgId, group.groupId, state, signal);
      if (!signal.aborted) {
        onChanged(next);
        setChanged(next.state);
      }
    });
  }

  return (
    <div>
      <div className="sw-error-group__status" role="group" aria-label="Status">
        <span className="sw-tag" data-testid="error-state">
          {STATE_LABELS[group.state]}
        </span>
        {ERROR_STATES.filter((state) => state !== group.state).map((state) => (
          <button
            key={state}
            type="button"
            className="sw-button sw-button--plain sw-button--small"
            disabled={pending}
            onClick={() => {
              change(state);
            }}
          >
            {ACTIONS[state]}
          </button>
        ))}
        {pending && <span role="status">Updating…</span>}
      </div>
      {(changed !== null || error !== null) && (
        <div
          ref={outcome}
          tabIndex={-1}
          className="sw-error-group__outcome"
          data-testid="status-outcome"
        >
          {error === null ? (
            changed !== null && (
              <p role="status">
                This error is now {STATE_LABELS[changed].toLowerCase()}.
              </p>
            )
          ) : (
            <ErrorNotice message={error} />
          )}
        </div>
      )}
    </div>
  );
}
