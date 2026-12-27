/**
 * Mounts the console with a placeholder access token and this page's own
 * origin as its API, so a browser test can answer every request itself. Only
 * `console.html` loads it, and the production build never does.
 *
 * @packageDocumentation
 */

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from '../App';
import { createApiRequester, createQueryClient } from '../api/client';
import { createProjectsClient } from '../projects/client';
import '../theme.css';
import '../styles.css';

const root = document.getElementById('root');

if (root === null) {
  throw new Error('The #root element is missing from console.html.');
}

const connection = {
  baseUrl: window.location.origin,
  getAccessToken: () => Promise.resolve('placeholder'),
};

createRoot(root).render(
  <StrictMode>
    <App
      client={createQueryClient(connection)}
      projects={createProjectsClient(createApiRequester(connection))}
    />
  </StrictMode>
);
