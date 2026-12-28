/**
 * A project's ingest keys, masked, with rotate and revoke actions.
 *
 * @packageDocumentation
 */

import type { InfiniteListResult } from '@webbpulse/api-client/react';
import { useState } from 'react';
import { ListEnd, ListTotal } from '../ui/ListEnd';
import { useListSource } from '../ui/loadSource';
import { LoadView } from '../ui/LoadView';
import { maskKey, maskedDsn, servesDsn } from './dsn';
import type { IngestKey, Project } from './schemas';
import type { ActionState } from './useAction';

/** Props for {@link KeyList}. */
export interface KeyListProps {
  /** The project whose keys these are. */
  readonly project: Project;
  /** The listing. */
  readonly keys: InfiniteListResult<IngestKey>;
  /** The rotate and revoke action, shared so only one runs at a time. */
  readonly action: ActionState;
  /** Rotates a key. */
  readonly onRotate: (key: IngestKey) => void;
  /** Revokes a key. */
  readonly onRevoke: (key: IngestKey) => void;
}

/**
 * Formats an ISO instant as a short UTC date and time.
 *
 * @param iso - The instant, or empty.
 * @returns The formatted instant, or "never" when empty.
 */
function formatInstant(iso: string): string {
  if (iso === '') {
    return 'never';
  }
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : `${date.toISOString().slice(0, 16).replace('T', ' ')} UTC`;
}

/**
 * Lists the keys, never showing more of a key than its prefix.
 *
 * @param props - The listing and its actions.
 * @returns The key list.
 */
export function KeyList({
  project,
  keys,
  action,
  onRotate,
  onRevoke,
}: KeyListProps) {
  const source = useListSource(keys);
  const [confirming, setConfirming] = useState<string | null>(null);

  return (
    <LoadView
      source={source}
      label="Loading ingest keys"
      empty={
        <p className="sw-empty">
          No ingest keys yet. Mint one to start sending telemetry.
        </p>
      }
    >
      {(items) => (
        <>
          <ListTotal list={keys} one="key" many="keys" />
          <ul className="sw-keys" aria-label="Ingest keys">
            {items.map((key) => {
              const revoked = key.revokedAt !== '';
              return (
                <li key={key.keyId} className="sw-key">
                  <div className="sw-key__head">
                    <strong>
                      {key.name === '' ? 'Unnamed key' : key.name}
                    </strong>
                    <code>{maskKey(key)}</code>
                    {revoked && <span className="sw-tag">Revoked</span>}
                  </div>
                  {servesDsn(key) && (
                    <code className="sw-key__dsn">
                      <span className="sw-visually-hidden">Masked DSN: </span>
                      {maskedDsn(project.dsnTemplate, key)}
                    </code>
                  )}
                  <p className="sw-muted">
                    Created {formatInstant(key.createdAt)} · last used{' '}
                    {formatInstant(key.lastUsedAt)}
                    {revoked && ` · revoked ${formatInstant(key.revokedAt)}`}
                  </p>
                  {!revoked && (
                    <div className="sw-key__actions">
                      <button
                        type="button"
                        className="sw-button sw-button--small"
                        disabled={action.pending}
                        onClick={() => {
                          onRotate(key);
                        }}
                      >
                        Rotate
                      </button>
                      {confirming === key.keyId ? (
                        <>
                          <button
                            type="button"
                            className="sw-button sw-button--small sw-button--danger"
                            disabled={action.pending}
                            onClick={() => {
                              setConfirming(null);
                              onRevoke(key);
                            }}
                          >
                            Confirm revoke
                          </button>
                          <button
                            type="button"
                            className="sw-button sw-button--small sw-button--plain"
                            onClick={() => {
                              setConfirming(null);
                            }}
                          >
                            Keep
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="sw-button sw-button--small sw-button--plain"
                          disabled={action.pending}
                          onClick={() => {
                            setConfirming(key.keyId);
                          }}
                        >
                          Revoke
                        </button>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          <ListEnd list={keys} label="more ingest keys" />
        </>
      )}
    </LoadView>
  );
}
