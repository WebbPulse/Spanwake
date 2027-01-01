/**
 * The frame around every console view: the top bar, the side navigation and
 * the view itself.
 *
 * @packageDocumentation
 */

import { LeanRouteErrorBoundary } from '@webbpulse/app-shell/react-router/lean';
import { ThemeToggle } from '@webbpulse/ui';
import {
  use,
  useId,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { SignOutButton } from '../account/AccountScreen';
import { appConfig } from '../config/app';
import { OrgSlugContext } from '../navigation/orgSlug';
import { RouteLink } from '../navigation/RouteLink';
import { consoleHref, type ConsoleRoute } from '../navigation/route';
import { themeStore } from '../theme/themeStore';
import { Logo } from '../ui/Logo';
import { ErrorNotice, Loading } from '../ui/Status';
import type { ConsoleArea } from './areas';

/** Props for {@link ConsoleShell}. */
export interface ConsoleShellProps {
  /** The areas the navigation lists. */
  readonly areas: readonly ConsoleArea[];
  /** The route on screen. */
  readonly route: ConsoleRoute;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** Shown in the top bar before the theme toggle, such as the org switcher. */
  readonly actions: ReactNode;
  /** The view. */
  readonly children: ReactNode;
}

/**
 * Frames a console view. On a narrow screen the navigation folds behind a
 * button, which going to a page or pressing Escape closes again.
 *
 * @param props - The areas, the current route, the top bar actions and the view.
 * @returns The page's root element.
 */
export function ConsoleShell({
  areas,
  route,
  navigate,
  actions,
  children,
}: ConsoleShellProps) {
  const orgSlug = use(OrgSlugContext);
  const navId = useId();
  const [open, setOpen] = useState(false);

  /**
   * Folds the navigation away on Escape.
   *
   * @param event - The key press.
   */
  function onKeyDown(event: KeyboardEvent): void {
    if (event.key === 'Escape') {
      setOpen(false);
    }
  }

  return (
    <div className="sw-console" data-testid="page-console">
      <header className="sw-topbar" onKeyDown={onKeyDown}>
        <button
          type="button"
          className="sw-button sw-button--plain sw-button--small sw-sidenav__toggle"
          aria-expanded={open}
          aria-controls={navId}
          onClick={() => {
            setOpen((value) => !value);
          }}
        >
          Menu
        </button>
        <Logo />
        <div className="sw-topbar__end">
          {actions}
          <ThemeToggle store={themeStore} className="sw-theme-toggle" />
          <SignOutButton />
        </div>
      </header>
      <div className="sw-shell">
        <nav
          id={navId}
          aria-label="Console"
          className={open ? 'sw-sidenav sw-sidenav--open' : 'sw-sidenav'}
          onKeyDown={onKeyDown}
        >
          {areas.map((area) => {
            const current = area.views.includes(route.view);
            return (
              <RouteLink
                key={area.label}
                navigate={(to) => {
                  setOpen(false);
                  navigate(to);
                }}
                to={area.to}
                current={current}
                className={current ? 'sw-nav sw-nav--active' : 'sw-nav'}
              >
                {area.label}
              </RouteLink>
            );
          })}
        </nav>
        <main className="sw-main">
          <LeanRouteErrorBoundary
            resetKey={consoleHref(orgSlug, route)}
            fallback={({ retry, reloading }) =>
              reloading ? (
                <Loading label="Loading the latest version" />
              ) : (
                <section data-testid="page-crashed">
                  <h2>This page stopped working</h2>
                  <ErrorNotice
                    message="Something went wrong while showing this page."
                    onRetry={retry}
                  />
                </section>
              )
            }
          >
            {children}
          </LeanRouteErrorBoundary>
        </main>
      </div>
      {import.meta.env.DEV && (
        <footer className="sw-footer" data-testid="console-api">
          API: {appConfig.apiBaseUrl}
        </footer>
      )}
    </div>
  );
}
