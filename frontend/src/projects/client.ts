/**
 * The console's client for projects and their ingest keys.
 *
 * @packageDocumentation
 */

import { empty } from '../api/decode';
import type { ApiRequester } from '../api/client';
import {
  cursorPageDecoder,
  ingestKeyDecoder,
  mintedKeyDecoder,
  projectDecoder,
  type CursorPage,
  type IngestKey,
  type MintedKey,
  type Project,
} from './schemas';

/** The scope an ingest key needs to send telemetry. */
export const INGEST_SCOPE = 'ingest:write';

/** The projects and keys operations the console uses. */
export interface ProjectsClient {
  /** Lists one page of an org's projects. */
  readonly listProjects: (
    orgId: string,
    cursor: string | null,
    signal: AbortSignal
  ) => Promise<CursorPage<Project>>;
  /** Reads one project. */
  readonly getProject: (
    orgId: string,
    projectId: string,
    signal: AbortSignal
  ) => Promise<Project>;
  /** Creates a project. */
  readonly createProject: (
    orgId: string,
    name: string,
    signal: AbortSignal
  ) => Promise<Project>;
  /** Lists one page of a project's keys, revoked ones included. */
  readonly listKeys: (
    orgId: string,
    projectId: string,
    cursor: string | null,
    signal: AbortSignal
  ) => Promise<CursorPage<IngestKey>>;
  /** Mints an ingest key; the answer is the only time its secret is sent. */
  readonly mintKey: (
    orgId: string,
    projectId: string,
    name: string,
    signal: AbortSignal
  ) => Promise<MintedKey>;
  /** Replaces a key with a new one and revokes the old one at once. */
  readonly rotateKey: (
    orgId: string,
    projectId: string,
    keyId: string,
    signal: AbortSignal
  ) => Promise<MintedKey>;
  /** Revokes a key. */
  readonly revokeKey: (
    orgId: string,
    projectId: string,
    keyId: string,
    signal: AbortSignal
  ) => Promise<void>;
}

/**
 * Builds the path of an org's projects, or of one project.
 *
 * @param orgId - The org.
 * @param projectId - The project, if the path names one.
 * @returns The path.
 */
function projectsPath(orgId: string, projectId?: string): string {
  const base = `/v1/orgs/${encodeURIComponent(orgId)}/projects`;
  return projectId === undefined
    ? base
    : `${base}/${encodeURIComponent(projectId)}`;
}

/**
 * Adds a cursor to a listing path.
 *
 * @param path - The listing path.
 * @param cursor - The cursor, or null for the first page.
 * @returns The path with its query string.
 */
function withCursor(path: string, cursor: string | null): string {
  return cursor === null
    ? path
    : `${path}?${new URLSearchParams({ cursor }).toString()}`;
}

/**
 * Builds a projects client over a shared API requester.
 *
 * @param request - The authenticated request function.
 * @returns The client.
 */
export function createProjectsClient(request: ApiRequester): ProjectsClient {
  return {
    listProjects: (orgId, cursor, signal) =>
      request(
        withCursor(projectsPath(orgId), cursor),
        { method: 'GET', signal },
        cursorPageDecoder(projectDecoder)
      ),
    getProject: (orgId, projectId, signal) =>
      request(
        projectsPath(orgId, projectId),
        { method: 'GET', signal },
        projectDecoder
      ),
    createProject: (orgId, name, signal) =>
      request(
        projectsPath(orgId),
        { method: 'POST', body: { name }, signal },
        projectDecoder
      ),
    listKeys: (orgId, projectId, cursor, signal) =>
      request(
        withCursor(`${projectsPath(orgId, projectId)}/api-keys`, cursor),
        { method: 'GET', signal },
        cursorPageDecoder(ingestKeyDecoder)
      ),
    mintKey: (orgId, projectId, name, signal) =>
      request(
        `${projectsPath(orgId, projectId)}/api-keys`,
        {
          method: 'POST',
          body: { name, scopes: [INGEST_SCOPE], key_format: 'hex32' },
          signal,
        },
        mintedKeyDecoder
      ),
    rotateKey: (orgId, projectId, keyId, signal) =>
      request(
        `${projectsPath(orgId, projectId)}/api-keys/${encodeURIComponent(keyId)}/rotate`,
        { method: 'POST', body: { grace_seconds: 0 }, signal },
        mintedKeyDecoder
      ),
    revokeKey: async (orgId, projectId, keyId, signal) => {
      await request(
        `${projectsPath(orgId, projectId)}/api-keys/${encodeURIComponent(keyId)}`,
        { method: 'DELETE', signal },
        empty
      );
    },
  };
}
