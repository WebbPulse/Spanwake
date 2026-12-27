import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { createApiRequester, createQueryClient } from './api/client';
import { appConfig } from './config/app';
import { createProjectsClient } from './projects/client';
import './theme.css';
import './styles.css';

const root = document.getElementById('root');

if (root === null) {
  throw new Error('The #root element is missing from index.html.');
}

const connection = {
  baseUrl: appConfig.apiBaseUrl,
  getAccessToken: () => Promise.resolve(null),
};
const client = createQueryClient(connection);
const projects = createProjectsClient(createApiRequester(connection));

createRoot(root).render(
  <StrictMode>
    <App client={client} projects={projects} />
  </StrictMode>
);
