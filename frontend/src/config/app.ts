/**
 * Runtime console configuration read from the Vite environment.
 */

import { loadAppConfig, type AppConfig } from '@webbpulse/config';

/** The API origin a local dev server talks to when no base URL is set. */
export const LOCAL_API_BASE_URL = 'http://localhost:8000';

/** The published address that reaches Spanwake. */
export const SUPPORT_EMAIL = 'support@spanwake.dev';

/**
 * Loads and validates the console's configuration from an environment bag.
 * Exported apart from the singleton so tests can pass a synthetic bag.
 *
 * @param env - The Vite environment to read, normally `import.meta.env`.
 * @returns The validated configuration.
 * @throws ConfigError when a variable is present but invalid.
 */
export const loadSpanwakeConfig = (env: ImportMetaEnv): AppConfig =>
  loadAppConfig(env, {
    defaultApiBaseUrl: LOCAL_API_BASE_URL,
    defaultAppName: 'Spanwake',
  });

/** The resolved configuration this bundle holds for its lifetime. */
export const appConfig: AppConfig = loadSpanwakeConfig(import.meta.env);
