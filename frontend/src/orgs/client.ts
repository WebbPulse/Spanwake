/**
 * The console's org calls: the signed-in user's orgs, in the shape the shared
 * org provider reads, and creating one.
 *
 * @packageDocumentation
 */

import { ApiClient, type ApiClientOptions } from '@webbpulse/api-client';
import { parseOrgSummary, type OrgSummary } from '@webbpulse/tenancy';
import type { ApiRequester } from '../api/client';
import { isRecord } from '../api/decode';

/** The route that answers the signed-in user's profile and orgs. */
export const PROFILE_PATH = '/v1/me';

/** The `localStorage` key that remembers the last org. */
export const ORG_STORAGE_KEY = 'spanwake.org';

/** The route that creates an org. */
const ORGS_PATH = '/v1/orgs';

/**
 * Replaces a profile body with the org list it holds.
 *
 * @param response - The profile route's answer.
 * @returns The same answer with the org list as its body, or the answer
 *   untouched when it failed or holds no org list.
 */
async function unwrapOrgs(response: Response): Promise<Response> {
  if (!response.ok) {
    return response;
  }
  const body: unknown = await response
    .clone()
    .json()
    .catch(() => null);
  return isRecord(body) && Array.isArray(body['orgs'])
    ? Response.json(body['orgs'], { status: response.status })
    : response;
}

/**
 * Builds the API client the shared `OrgProvider` lists orgs through. The
 * provider expects a bare array, while `GET /v1/me` answers a profile with the
 * orgs inside, so this client hands the provider that inner list.
 *
 * @param options - The shared API client's options.
 * @returns The client, for use with {@link PROFILE_PATH}.
 */
export function createOrgListClient(options: ApiClientOptions): ApiClient {
  const fetchImpl = options.fetch ?? globalThis.fetch.bind(globalThis);
  return new ApiClient({
    ...options,
    fetch: async (input, init) => unwrapOrgs(await fetchImpl(input, init)),
  });
}

/** What a new org is created with. */
export interface NewOrg {
  /** The display name. */
  readonly name: string;
  /** The unique short name. */
  readonly slug: string;
}

/** Creates an org the signed-in user then owns. */
export type CreateOrg = (
  org: NewOrg,
  signal: AbortSignal
) => Promise<OrgSummary>;

/**
 * Builds the call that creates an org.
 *
 * @param request - The authenticated request function.
 * @returns The call.
 */
export function createOrgCreator(request: ApiRequester): CreateOrg {
  return (org, signal) =>
    request(
      ORGS_PATH,
      { method: 'POST', body: { name: org.name, slug: org.slug }, signal },
      (value) => parseOrgSummary(value)
    );
}
