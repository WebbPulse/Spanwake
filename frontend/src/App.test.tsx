import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { App } from './App';
import { appConfig } from './config/app';

describe('App', () => {
  it('renders the Spanwake console heading', () => {
    render(<App />);

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Spanwake'
    );
    expect(screen.getByTestId('page-console')).toBeInTheDocument();
  });

  it('names the API the console is configured for', () => {
    render(<App />);

    expect(screen.getByTestId('console-api')).toHaveTextContent(
      appConfig.apiBaseUrl
    );
  });
});
