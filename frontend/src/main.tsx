import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { createConsoleAuth } from './account/session';
import { appConfig } from './config/app';
import { connectConsole } from './connect';
import { Root } from './Root';
import './theme.css';
import './styles.css';
import './account/account.css';

const root = document.getElementById('root');

if (root === null) {
  throw new Error('The #root element is missing from index.html.');
}

const { apiBaseUrl: baseUrl } = appConfig;
const auth = createConsoleAuth({ baseUrl });

createRoot(root).render(
  <StrictMode>
    <BrowserRouter>
      <Root {...connectConsole({ baseUrl, auth })} />
    </BrowserRouter>
  </StrictMode>
);
