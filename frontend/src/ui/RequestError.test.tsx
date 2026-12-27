import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, NetworkError } from '../api/client';
import { classifyFailure } from '../api/failure';
import { RequestError } from './RequestError';

afterEach(() => {
  vi.useRealTimers();
});

describe('RequestError', () => {
  it('offers a retry for a network failure', () => {
    const onRetry = vi.fn();
    render(
      <RequestError
        failure={classifyFailure(new NetworkError(null))}
        onRetry={onRetry}
      />
    );

    expect(screen.getByRole('alert')).toHaveTextContent('could not be reached');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('offers no retry when access is refused', () => {
    render(
      <RequestError
        failure={classifyFailure(new ApiError(403, null))}
        onRetry={vi.fn()}
      />
    );

    expect(screen.getByRole('alert')).toHaveTextContent('do not have access');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('holds the retry back until Retry-After has passed', () => {
    vi.useFakeTimers();
    render(
      <RequestError
        failure={classifyFailure(new ApiError(429, null, 30))}
        onRetry={vi.fn()}
      />
    );

    expect(screen.getByRole('alert')).toHaveTextContent('Wait 30 seconds');
    act(() => {
      vi.advanceTimersByTime(29_000);
    });
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled();
  });
});
