import { fireEvent, render, screen, within } from '@testing-library/react';
import { AuthProvider } from '@webbpulse/auth/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_LOG_SEARCH } from '../logs/filters';
import type { ConsoleRoute } from '../navigation/route';
import { FakeApi } from '../test/FakeApi';
import { THEME_STORAGE_KEY, themeStore } from '../theme/themeStore';
import { CONSOLE_AREAS } from './areas';
import { ConsoleShell } from './ConsoleShell';

const LOGS: ConsoleRoute = { view: 'logs', search: DEFAULT_LOG_SEARCH };

/**
 * Builds the shell around a view.
 *
 * @param children - The view.
 * @param route - The route on screen.
 * @returns The element to render.
 */
function shell(children: ReactNode, route: ConsoleRoute = LOGS) {
  return (
    <MemoryRouter>
      <AuthProvider client={new FakeApi().auth}>
        <ConsoleShell
          areas={CONSOLE_AREAS}
          route={route}
          navigate={vi.fn()}
          actions={null}
        >
          {children}
        </ConsoleShell>
      </AuthProvider>
    </MemoryRouter>
  );
}

/**
 * A view that fails to render.
 *
 * @returns Never.
 */
function Broken(): ReactNode {
  throw new Error('no');
}

describe('ConsoleShell', () => {
  afterEach(() => {
    themeStore.setPreference('system');
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it('paints and saves the theme the toggle moves to', () => {
    render(shell(null));
    const toggle = screen.getByRole('button', { name: /^System theme/ });

    fireEvent.click(toggle);
    expect(toggle).toHaveAccessibleName('Light theme');
    expect(document.documentElement).toHaveAttribute('data-theme', 'light');
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toContain('light');

    fireEvent.click(toggle);
    expect(toggle).toHaveAccessibleName('Dark theme');
    expect(document.documentElement).toHaveAttribute('data-theme', 'dark');
  });

  it('shows the contact address under a view', () => {
    render(shell(null));

    expect(
      within(screen.getByRole('contentinfo')).getByRole('link', {
        name: 'support@spanwake.dev',
      })
    ).toHaveAttribute('href', 'mailto:support@spanwake.dev');
  });

  it('keeps the navigation when a view crashes, and recovers on another view', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { rerender } = render(shell(<Broken />));

    expect(screen.getByTestId('page-crashed')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Logs' })).toBeInTheDocument();

    rerender(shell(<p>Fine</p>, { view: 'not-found' }));
    expect(screen.getByText('Fine')).toBeInTheDocument();
  });
});
