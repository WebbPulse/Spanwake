/**
 * One project: where to send telemetry, and its ingest keys.
 *
 * @packageDocumentation
 */

import { useCallback, useMemo, useState, type FormEvent } from 'react';
import { useAsyncResult, usePagedQuery } from '../api/hooks';
import { formatCount } from '../format';
import { CopyButton } from '../ui/CopyButton';
import { RequestError } from '../ui/RequestError';
import { ErrorNotice, Loading } from '../ui/Status';
import { useProjectsClient } from './context';
import { cursorSource } from './cursorSource';
import { KeyList } from './KeyList';
import { OneTimeKey } from './OneTimeKey';
import type { IngestKey, MintedKey, Project } from './schemas';
import { useAction } from './useAction';

/** Props for {@link ProjectDetail}. */
export interface ProjectDetailProps {
  /** The org the project belongs to. */
  readonly orgId: string;
  /** The project to show. */
  readonly projectId: string;
}

/**
 * Loads a project and shows its endpoints and keys.
 *
 * @param props - The org and project.
 * @returns The project panel.
 */
export function ProjectDetail({ orgId, projectId }: ProjectDetailProps) {
  const client = useProjectsClient();
  const task = useCallback(
    (signal: AbortSignal) => client.getProject(orgId, projectId, signal),
    [client, orgId, projectId]
  );
  const project = useAsyncResult(task);

  if (project.status === 'idle' || project.status === 'loading') {
    return <Loading label="Loading project" />;
  }
  if (project.status === 'error') {
    return <RequestError failure={project.failure} onRetry={project.retry} />;
  }
  return <ProjectKeys orgId={orgId} project={project.value} />;
}

/** Props for {@link ProjectKeys}. */
interface ProjectKeysProps {
  /** The org the project belongs to. */
  readonly orgId: string;
  /** The loaded project. */
  readonly project: Project;
}

/**
 * Shows a loaded project's endpoints, its keys and the mint form.
 *
 * @param props - The org and project.
 * @returns The project's sections.
 */
function ProjectKeys({ orgId, project }: ProjectKeysProps) {
  const client = useProjectsClient();
  const { projectId } = project;
  const [version, setVersion] = useState(0);
  const [minted, setMinted] = useState<MintedKey | null>(null);
  const [name, setName] = useState('');
  const action = useAction();

  const source = useMemo(
    () =>
      cursorSource<IngestKey>(version, (cursor, signal) =>
        client.listKeys(orgId, projectId, cursor, signal)
      ),
    [client, orgId, projectId, version]
  );
  const [keys, loadMore] = usePagedQuery(source);

  /**
   * Shows a new secret once and reloads the listing.
   *
   * @param key - The key just minted or rotated.
   */
  function reveal(key: MintedKey): void {
    setMinted(key);
    setVersion((current) => current + 1);
  }

  /**
   * Mints a key with the typed name.
   *
   * @param event - The form submission.
   */
  function onMint(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const label = name.trim();
    action.run(async (signal) => {
      const key = await client.mintKey(orgId, projectId, label, signal);
      setName('');
      reveal(key);
    });
  }

  /**
   * Rotates a key, revoking the old one at once.
   *
   * @param key - The key to replace.
   */
  function onRotate(key: IngestKey): void {
    action.run(async (signal) => {
      reveal(await client.rotateKey(orgId, projectId, key.keyId, signal));
    });
  }

  /**
   * Revokes a key.
   *
   * @param key - The key to revoke.
   */
  function onRevoke(key: IngestKey): void {
    action.run(async (signal) => {
      await client.revokeKey(orgId, projectId, key.keyId, signal);
      setVersion((current) => current + 1);
    });
  }

  return (
    <div className="sw-project" data-testid="project-detail">
      <h2>{project.name}</h2>
      <dl className="sw-facts">
        <dt>OTLP endpoint</dt>
        <dd className="sw-copyable">
          <code data-testid="otlp-endpoint">{project.otlpEndpoint}</code>
          <CopyButton value={project.otlpEndpoint} label="OTLP endpoint" />
        </dd>
        <dt>Project id</dt>
        <dd>
          <code>{project.projectId}</code>
        </dd>
        <dt>Daily quota</dt>
        <dd>
          {project.dailyQuotaBytes === null
            ? 'Plan default'
            : `${formatCount(project.dailyQuotaBytes)} bytes`}
        </dd>
      </dl>
      {minted !== null && (
        <OneTimeKey
          project={project}
          minted={minted}
          onDone={() => {
            setMinted(null);
          }}
        />
      )}
      <section aria-labelledby="sw-keys-title" className="sw-keys-section">
        <h3 id="sw-keys-title">Ingest keys</h3>
        <p className="sw-muted">
          One key serves both the Sentry DSN and the OTLP bearer header.
        </p>
        <form className="sw-search" onSubmit={onMint}>
          <label className="sw-search__text">
            Key name
            <input
              type="text"
              value={name}
              maxLength={100}
              placeholder="production-web"
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          </label>
          <button type="submit" className="sw-button" disabled={action.pending}>
            {action.pending ? 'Working' : 'Mint key'}
          </button>
        </form>
        {action.error !== null && <ErrorNotice message={action.error} />}
        <KeyList
          project={project}
          keys={keys}
          loadMore={loadMore}
          action={action}
          onRotate={onRotate}
          onRevoke={onRevoke}
        />
      </section>
    </div>
  );
}
