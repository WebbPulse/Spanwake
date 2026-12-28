import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Logo } from './Logo';

describe('Logo', () => {
  it('shows the mark beside a heading named only by the wordmark', () => {
    render(<Logo />);

    const heading = screen.getByRole('heading', { level: 1, name: 'Spanwake' });

    expect(heading.querySelector('img')).toHaveAttribute('alt', '');
  });
});
