/**
 * The console's saved light, dark or system theme.
 *
 * @packageDocumentation
 */

import { createThemeStore } from '@webbpulse/app-shell/theme';

/** The `localStorage` key that remembers the chosen theme. */
export const THEME_STORAGE_KEY = 'spanwake.theme';

/** The one theme store every page reads and sets. */
export const themeStore = createThemeStore({
  storageKey: THEME_STORAGE_KEY,
  defaultPreference: 'system',
  serverResolved: 'dark',
});

/**
 * Paints the saved theme and keeps it painted while the page is open, on the
 * account screens as well as the console.
 *
 * @returns A function that stops following the system and other tabs.
 */
export function startTheme(): () => void {
  themeStore.apply();
  return themeStore.subscribe(() => undefined);
}
