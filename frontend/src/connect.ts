/**
 * Wires every client the console uses to one session, so each request carries
 * the signed-in user's current access token.
 *
 * @packageDocumentation
 */

import type { AnyAuthClient } from '@webbpulse/auth/react';
import { identityOriginFrom } from '@webbpulse/auth/browser';
import { createApiRequester, createQueryClient } from './api/client';
import { createErrorGroupsClient } from './errors/client';
import { createCatalogClient } from './logs/catalog';
import { createOrgCreator, createOrgListClient } from './orgs/client';
import { createProjectsClient } from './projects/client';
import type { RootProps } from './Root';

/** What the console's clients are built from. */
export interface ConnectOptions {
  /** The API's origin. */
  readonly baseUrl: string;
  /** The session. */
  readonly auth: AnyAuthClient;
  /** The fetch to use; injectable for tests. */
  readonly fetchImpl?: typeof fetch;
}

/**
 * Builds the console's clients over a session.
 *
 * @param options - The API's origin, the session and the fetch.
 * @returns The root component's props.
 */
export function connectConsole({
  baseUrl,
  auth,
  fetchImpl = globalThis.fetch.bind(globalThis),
}: ConnectOptions): RootProps {
  const connection = {
    baseUrl,
    fetch: fetchImpl,
    getAccessToken: () => auth.waitForToken(),
  };
  const request = createApiRequester(connection);
  return {
    auth,
    orgList: createOrgListClient({
      baseUrl,
      auth,
      probePath: '/health',
      fetch: fetchImpl,
    }),
    createOrg: createOrgCreator(request),
    identityOrigin: identityOriginFrom(baseUrl),
    queryClientFor: (orgId) => createQueryClient(orgId, connection),
    projects: createProjectsClient(request),
    catalog: createCatalogClient(request),
    errors: createErrorGroupsClient(request),
  };
}
