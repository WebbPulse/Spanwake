/**
 * The footer under every console page, signed in or not.
 *
 * @packageDocumentation
 */

import { appConfig, SUPPORT_EMAIL } from '../config/app';

/**
 * Shows how to reach Spanwake by email, and the API address in a development
 * build.
 *
 * @returns The footer.
 */
export function ConsoleFooter() {
  return (
    <footer className="sw-footer">
      <span>
        Contact Spanwake:{' '}
        <a href={`mailto:${SUPPORT_EMAIL}`}>{SUPPORT_EMAIL}</a>
      </span>
      {import.meta.env.DEV && (
        <span data-testid="console-api">API: {appConfig.apiBaseUrl}</span>
      )}
    </footer>
  );
}
