/**
 * The console's org calls: the signed-in user's orgs, in the shape the shared
 * org provider reads, and creating one.
 *
 * @packageDocumentation
 */

import { ApiClient, type ApiClientOptions } from '@webbpulse/api-client';
import {
  fetchMyOrgs,
  parseOrgSummary,
  type OrgSummary,
} from '@webbpulse/tenancy';
import { timerSleep, type ApiRequester } from '../api/client';
import { isRecord } from '../api/decode';

/** The route that answers the signed-in user's profile and orgs. */
export const PROFILE_PATH = '/v1/me';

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

/** How often the org list is read for a new org before moving on without it. */
const LISTING_READS = 5;

/** How long to wait between those reads, in milliseconds. */
const LISTING_INTERVAL_MS = 400;

/**
 * Waits for a new org to show up in its owner's org list, which can lag the
 * write. Opening the console before then would send a user with one org back to
 * creating their first.
 *
 * @param orgList - The client the org list is read through.
 * @param orgId - The new org.
 * @param signal - Stops the wait.
 */
async function waitUntilListed(
  orgList: ApiClient,
  orgId: string,
  signal: AbortSignal
): Promise<void> {
  for (let read = 1; read <= LISTING_READS; read += 1) {
    const orgs = await fetchMyOrgs(orgList, { path: PROFILE_PATH, signal });
    if (orgs.some((org) => org.orgId === orgId) || read === LISTING_READS) {
      return;
    }
    await timerSleep(LISTING_INTERVAL_MS, signal);
  }
}

/**
 * Builds the call that creates an org and waits for its owner's org list to
 * hold it. The org exists even when the list cannot be read, so that is not a
 * failure to create it.
 *
 * @param request - The authenticated request function.
 * @param orgList - The client the org list is read through.
 * @returns The call.
 */
export function createOrgCreator(
  request: ApiRequester,
  orgList: ApiClient
): CreateOrg {
  return async ({ name, slug }, signal) => {
    const org = await request(
      ORGS_PATH,
      { method: 'POST', body: { name, slug }, signal },
      (value) => parseOrgSummary(value)
    );
    await waitUntilListed(orgList, org.orgId, signal).catch(() => undefined);
    return org;
  };
}
