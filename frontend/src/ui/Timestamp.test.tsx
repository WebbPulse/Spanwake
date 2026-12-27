import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { formatLocalTimestamp } from '../format';
import { Timestamp } from './Timestamp';

const INSTANT = Date.parse('2026-12-26T14:03:07.412Z') * 1e6;

describe('Timestamp', () => {
  it('shows local time and puts the exact UTC instant on hover', () => {
    render(<Timestamp unixNano={INSTANT} />);
    const element = screen.getByText(formatLocalTimestamp(INSTANT));
    expect(element).toHaveAttribute('title', '2026-12-26 14:03:07.412Z');
    expect(element).toHaveAttribute('datetime', '2026-12-26T14:03:07.412Z');
    expect(element.textContent).not.toMatch(/\.\d{3}/);
  });
});
