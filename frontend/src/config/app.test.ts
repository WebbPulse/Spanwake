import { describe, expect, it } from 'vitest';
import { LOCAL_API_BASE_URL, loadSpanwakeConfig } from './app';

/**
 * Builds a production environment bag holding only the keys under test.
 *
 * @param values - The variables to add to the bag.
 * @returns The environment bag.
 */
const env = (values: Record<string, unknown>): ImportMetaEnv => ({
  DEV: false,
  PROD: true,
  SSR: false,
  MODE: 'production',
  BASE_URL: '/',
  ...values,
});

describe('loadSpanwakeConfig', () => {
  it('reads the API base URL the build was given', () => {
    const config = loadSpanwakeConfig(
      env({ VITE_API_BASE_URL: 'https://api.staging.spanwake.dev' })
    );

    expect(config.apiBaseUrl).toBe('https://api.staging.spanwake.dev');
  });

  it('falls back to the local API when no base URL is set', () => {
    expect(loadSpanwakeConfig(env({})).apiBaseUrl).toBe(LOCAL_API_BASE_URL);
  });

  it('rejects a base URL that is not a URL', () => {
    expect(() =>
      loadSpanwakeConfig(env({ VITE_API_BASE_URL: 'not a url' }))
    ).toThrow();
  });
});
