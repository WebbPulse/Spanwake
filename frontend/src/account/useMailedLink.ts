/**
 * Keeps a mailed link's single-use token out of the address bar.
 *
 * @packageDocumentation
 */

import { LINK_TOKEN_PARAM } from '@webbpulse/auth';
import { useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';

/**
 * Removes the link token from the current history entry, keeping the path,
 * every other query parameter, the fragment and the router's entry state.
 */
function stripLinkToken(): void {
  const url = new URL(window.location.href);
  if (!url.searchParams.has(LINK_TOKEN_PARAM)) {
    return;
  }
  url.searchParams.delete(LINK_TOKEN_PARAM);
  window.history.replaceState(
    window.history.state,
    '',
    `${url.pathname}${url.search}${url.hash}`
  );
}

/**
 * Holds the link the page was opened with for as long as the page is mounted,
 * and strips its token from the URL on mount. Call it before any hook that
 * spends the token, so the URL is already clean when the request is sent.
 *
 * @returns The path and query string the page was opened with, token included.
 */
export function useMailedLink(): string {
  const { pathname, search } = useLocation();
  const [link] = useState(`${pathname}${search}`);

  useEffect(stripLinkToken, []);

  return link;
}
