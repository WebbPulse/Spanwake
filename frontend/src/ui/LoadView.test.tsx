import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { classifyFailure } from '../api/failure';
import { NetworkError } from '../api/client';
import type { LoadViewSource } from './loadSource';
import { LoadView } from './LoadView';

const PENDING: LoadViewSource<readonly string[]> = {
  isPending: true,
  data: null,
  failure: null,
  retry: vi.fn(),
};

/**
 * Draws a source of names.
 *
 * @param source - The source.
 * @returns The view.
 */
function view(source: LoadViewSource<readonly string[]>) {
  return (
    <LoadView source={source} label="Loading names" empty={<p>No names.</p>}>
      {(names) => <p>{names.join(' ')}</p>}
    </LoadView>
  );
}

afterEach(() => {
  vi.useRealTimers();
});

describe('LoadView', () => {
  it('waits before drawing the skeleton and never calls the wait empty', () => {
    vi.useFakeTimers();
    render(view(PENDING));

    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.queryByText('No names.')).not.toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(200);
    });

    expect(screen.getByRole('status', { name: 'Loading names' })).toBeVisible();
    expect(screen.queryByText('No names.')).not.toBeInTheDocument();
  });

  it('shows the empty view only for a settled, empty value', () => {
    const { rerender } = render(
      view({ ...PENDING, isPending: false, data: [] })
    );
    expect(screen.getByText('No names.')).toBeVisible();

    rerender(view({ ...PENDING, isPending: false, data: ['ada', 'lin'] }));
    expect(screen.getByText('ada lin')).toBeVisible();
    expect(screen.queryByText('No names.')).not.toBeInTheDocument();
  });

  it('shows a failure with its retry', () => {
    const retry = vi.fn();
    render(
      view({
        isPending: false,
        data: null,
        failure: classifyFailure(new NetworkError('offline')),
        retry,
      })
    );

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(retry).toHaveBeenCalledOnce();
    expect(screen.queryByText('No names.')).not.toBeInTheDocument();
  });
});
