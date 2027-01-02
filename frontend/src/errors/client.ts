/**
 * The console's client for error groups.
 *
 * @packageDocumentation
 */

import type { ApiRequester } from '../api/client';
import type { ErrorSearchState } from './filters';
import {
  errorGroupDecoder,
  errorGroupDetailDecoder,
  errorGroupPageDecoder,
  hourlyDecoder,
  type ErrorGroup,
  type ErrorGroupDetail,
  type ErrorGroupPage,
  type ErrorState,
  type HourlyCount,
} from './schemas';

/** The groups read per page. */
export const ERROR_PAGE_SIZE = 50;

/** The error group operations the console uses. */
export interface ErrorGroupsClient {
  /** Lists one page of an org's groups, with the total on the first page. */
  readonly listGroups: (
    orgId: string,
    search: ErrorSearchState,
    cursor: string | null,
    signal: AbortSignal
  ) => Promise<ErrorGroupPage>;
  /** Reads one group with its latest event and its breakdowns. */
  readonly readGroup: (
    orgId: string,
    groupId: string,
    signal: AbortSignal
  ) => Promise<ErrorGroupDetail>;
  /** Counts a group's occurrences in each of the last hours, oldest first. */
  readonly readHourly: (
    orgId: string,
    groupId: string,
    hours: number,
    signal: AbortSignal
  ) => Promise<readonly HourlyCount[]>;
  /** Resolves, ignores or reopens a group. */
  readonly setState: (
    orgId: string,
    groupId: string,
    state: ErrorState,
    signal: AbortSignal
  ) => Promise<ErrorGroup>;
}

/**
 * Builds the path of an org's error groups, or of one group.
 *
 * @param orgId - The org.
 * @param groupId - The group, if the path names one.
 * @returns The path.
 */
function groupsPath(orgId: string, groupId?: string): string {
  const base = `/v1/orgs/${encodeURIComponent(orgId)}/error-groups`;
  return groupId === undefined
    ? base
    : `${base}/${encodeURIComponent(groupId)}`;
}

/**
 * Writes a search as the listing's query string.
 *
 * @param search - The search.
 * @param cursor - The cursor, or null for the first page.
 * @returns The query string, without its leading `?`.
 */
function listQuery(search: ErrorSearchState, cursor: string | null): string {
  const params = new URLSearchParams({
    sort: search.sort,
    limit: String(ERROR_PAGE_SIZE),
  });
  const optional = {
    state: search.state,
    service: search.service,
    environment: search.environment,
    cursor,
  };
  for (const [name, value] of Object.entries(optional)) {
    if (value !== null) {
      params.set(name, value);
    }
  }
  return params.toString();
}

/**
 * Builds an error groups client over a shared API requester.
 *
 * @param request - The authenticated request function.
 * @returns The client.
 */
export function createErrorGroupsClient(
  request: ApiRequester
): ErrorGroupsClient {
  return {
    listGroups: (orgId, search, cursor, signal) =>
      request(
        `${groupsPath(orgId)}?${listQuery(search, cursor)}`,
        { method: 'GET', signal },
        errorGroupPageDecoder
      ),
    readGroup: (orgId, groupId, signal) =>
      request(
        groupsPath(orgId, groupId),
        { method: 'GET', signal },
        errorGroupDetailDecoder
      ),
    readHourly: (orgId, groupId, hours, signal) =>
      request(
        `${groupsPath(orgId, groupId)}/hourly?hours=${String(hours)}`,
        { method: 'GET', signal },
        hourlyDecoder
      ),
    setState: (orgId, groupId, state, signal) =>
      request(
        groupsPath(orgId, groupId),
        { method: 'PATCH', body: { state }, signal },
        errorGroupDecoder
      ),
  };
}
