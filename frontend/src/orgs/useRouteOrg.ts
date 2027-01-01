/**
 * Keeps the org a URL names and the org the console works in the same.
 *
 * @packageDocumentation
 */

import { isOrgId, type OrgSummary } from '@webbpulse/tenancy';
import { useOrg } from '@webbpulse/tenancy/react';
import { useEffect, useRef } from 'react';
import type { OrgReference } from '../navigation/route';

/**
 * Whether the org a URL names is the current one, is being switched to, or is
 * not one of the user's.
 */
export type RouteOrg = 'open' | 'switching' | 'not-found';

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
 * Reports whether a URL's org reference names an org.
 *
 * @param reference - The reference.
 * @param org - The org.
 * @returns True when they are the same org.
 */
function names(reference: OrgReference, org: OrgSummary): boolean {
  return reference.by === 'slug'
    ? reference.slug === org.slug
    : reference.orgId === org.orgId;
}

/**
 * Resolves the org a URL names against the user's own. Opening a URL for
 * another of the user's orgs switches to it, and switching org while a URL
 * names one moves the URL along.
 *
 * @param reference - The org the URL names, or null for the current one.
 * @param onSwitched - Called with the new org when the user switched away from
 *   the one the URL names.
 * @returns Whether the current org is the one to show, or that the user has no
 *   such org.
 */
export function useRouteOrg(
  reference: OrgReference | null,
  onSwitched: (org: OrgSummary) => void
): RouteOrg {
  const { org, orgs, switchOrg } = useOrg();
  const previousOrgId = useRef(org.orgId);
  const open = reference === null || names(reference, org);
  const target = open
    ? undefined
    : orgs.find((entry) => names(reference, entry) && isLive(entry));
  const targetId = target?.orgId;

  useEffect(() => {
    const switched = previousOrgId.current !== org.orgId;
    previousOrgId.current = org.orgId;
    if (open) {
      return;
    }
    if (switched) {
      onSwitched(org);
    } else if (targetId !== undefined && isOrgId(targetId)) {
      switchOrg(targetId);
    }
  }, [open, org, onSwitched, switchOrg, targetId]);

  if (open) {
    return 'open';
  }
  return target === undefined ? 'not-found' : 'switching';
}
