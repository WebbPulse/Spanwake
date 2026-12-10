import { appConfig } from './config/app';

/**
 * The Spanwake console shell, rendered until its first feature lands.
 *
 * @returns The page's root element.
 */
export function App() {
  return (
    <main data-testid="page-console">
      <h1>Spanwake</h1>
      <p>Traces, logs and metrics.</p>
      <p data-testid="console-api">API: {appConfig.apiBaseUrl}</p>
    </main>
  );
}
