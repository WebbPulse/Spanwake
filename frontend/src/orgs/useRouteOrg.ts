/**
 * Keeps the org a URL names and the org the console works in the same.
 *
 * @packageDocumentation
 */

import { isOrgId, type OrgSummary } from '@webbpulse/tenancy';
import { useOrg } from '@webbpulse/tenancy/react';
import { useEffect, useRef } from 'react';

/** Which org a route should show. */
export type RouteOrg =
  | { readonly status: 'open'; readonly orgId: string }
  | { readonly status: 'switching' }
  | { readonly status: 'not-found' };

/**
 * Reports whether an org can be worked in.
 *
 * @param org - The org.
 * @returns False once the org is being deleted.
 */
function isLive(org: OrgSummary): boolean {
  return org.status !== 'deleting' && org.status !== 'deleted';
}

/**
 * Resolves the org a URL names against the user's own. Opening a URL for
 * another of the user's orgs switches to it, and switching org while a URL
 * names one moves the URL along.
 *
 * @param routeOrgId - The org the URL names, or null for the current one.
 * @param onSwitched - Called with the new org when the user switched away from
 *   the one the URL names.
 * @returns The org to show, or that the user has no such org.
 */
export function useRouteOrg(
  routeOrgId: string | null,
  onSwitched: (orgId: string) => void
): RouteOrg {
  const { org, orgs, switchOrg } = useOrg();
  const previousOrgId = useRef(org.orgId);
  const reachable = orgs.some(
    (entry) => entry.orgId === routeOrgId && isLive(entry)
  );

  useEffect(() => {
    const switched = previousOrgId.current !== org.orgId;
    previousOrgId.current = org.orgId;
    if (routeOrgId === null || routeOrgId === org.orgId) {
      return;
    }
    if (switched) {
      onSwitched(org.orgId);
    } else if (reachable && isOrgId(routeOrgId)) {
      switchOrg(routeOrgId);
    }
  }, [org.orgId, onSwitched, reachable, routeOrgId, switchOrg]);

  if (routeOrgId === null || routeOrgId === org.orgId) {
    return { status: 'open', orgId: org.orgId };
  }
  return reachable ? { status: 'switching' } : { status: 'not-found' };
}
