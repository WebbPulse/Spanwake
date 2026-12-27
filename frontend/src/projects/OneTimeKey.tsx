/**
 * The one moment a new ingest key's plaintext is on screen.
 *
 * @packageDocumentation
 */

import { CopyButton } from '../ui/CopyButton';
import { renderDsn, servesDsn } from './dsn';
import type { MintedKey, Project } from './schemas';

/** Props for {@link OneTimeKey}. */
export interface OneTimeKeyProps {
  /** The project the key belongs to. */
  readonly project: Project;
  /** The key just minted or rotated, with its secret. */
  readonly minted: MintedKey;
  /** Forgets the secret. */
  readonly onDone: () => void;
}

/**
 * Shows a new key, its DSN and its OTLP header once, with copy actions.
 *
 * @param props - The project, the minted key and the dismiss handler.
 * @returns The reveal panel.
 */
export function OneTimeKey({ project, minted, onDone }: OneTimeKeyProps) {
  const dsn = servesDsn(minted)
    ? renderDsn(project.dsnTemplate, minted.secret)
    : null;
  const header = `Authorization: Bearer ${minted.secret}`;
  return (
    <section
      className="sw-reveal"
      aria-labelledby="sw-reveal-title"
      data-testid="one-time-key"
    >
      <h3 id="sw-reveal-title">
        New key{minted.name === '' ? '' : `: ${minted.name}`}
      </h3>
      <p className="sw-reveal__warning">
        Copy it now. This is the only time Spanwake shows the whole key.
      </p>
      <dl className="sw-secrets">
        <dt>Ingest key</dt>
        <dd>
          <code data-testid="secret-key">{minted.secret}</code>
          <CopyButton value={minted.secret} label="ingest key" />
        </dd>
        {dsn !== null && (
          <>
            <dt>Sentry DSN</dt>
            <dd>
              <code data-testid="secret-dsn">{dsn}</code>
              <CopyButton value={dsn} label="Sentry DSN" />
            </dd>
          </>
        )}
        <dt>OTLP header</dt>
        <dd>
          <code>{header}</code>
          <CopyButton value={header} label="OTLP header" />
        </dd>
      </dl>
      <button type="button" className="sw-button" onClick={onDone}>
        I have copied it
      </button>
    </section>
  );
}
