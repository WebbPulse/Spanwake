/**
 * A link to another console route that navigates in place.
 *
 * @packageDocumentation
 */

import type { MouseEvent, ReactNode } from 'react';
import { consoleHref, type ConsoleRoute } from './route';

/** Props for {@link RouteLink}. */
export interface RouteLinkProps {
  /** Where the link goes. */
  readonly to: ConsoleRoute;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** The link's content. */
  readonly children: ReactNode;
  /** An optional class name. */
  readonly className?: string;
  /** Whether the link goes to the page on screen. */
  readonly current?: boolean;
}

/**
 * Renders a real link, so it can be copied or opened in a new tab, that
 * navigates without a reload on a plain click.
 *
 * @param props - The destination, navigator and content.
 * @returns The anchor element.
 */
export function RouteLink({
  to,
  navigate,
  children,
  className,
  current = false,
}: RouteLinkProps) {
  /**
   * Navigates in place unless a modifier asks for a new tab or window.
   *
   * @param event - The click.
   */
  function onClick(event: MouseEvent<HTMLAnchorElement>): void {
    if (
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    navigate(to);
  }
  return (
    <a
      href={consoleHref(to)}
      onClick={onClick}
      className={className}
      aria-current={current ? 'page' : undefined}
    >
      {children}
    </a>
  );
}
