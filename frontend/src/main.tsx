import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { createQueryClient } from './api/client';
import { appConfig } from './config/app';
import './theme.css';
import './styles.css';

const root = document.getElementById('root');

if (root === null) {
  throw new Error('The #root element is missing from index.html.');
}

const client = createQueryClient({
  baseUrl: appConfig.apiBaseUrl,
  getAccessToken: () => Promise.resolve(null),
});

createRoot(root).render(
  <StrictMode>
    <App client={client} />
  </StrictMode>
);
