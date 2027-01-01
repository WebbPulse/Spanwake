import { createAuthClient } from '@webbpulse/auth';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { appConfig } from './config/app';
import { connectConsole } from './connect';
import { Root } from './Root';
import { startTheme } from './theme/themeStore';
import './theme.css';
import './styles.css';
import './account/account.css';

const root = document.getElementById('root');

if (root === null) {
  throw new Error('The #root element is missing from index.html.');
}

startTheme();

const { apiBaseUrl: baseUrl } = appConfig;
const auth = createAuthClient({ baseUrl });

createRoot(root).render(
  <StrictMode>
    <BrowserRouter>
      <Root {...connectConsole({ baseUrl, auth })} />
    </BrowserRouter>
  </StrictMode>
);
