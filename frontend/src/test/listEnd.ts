/**
 * Test control over when the end of an infinite list comes into view.
 *
 * @packageDocumentation
 */

import { act } from '@testing-library/react';
import { waitForListEndTrigger } from '@webbpulse/api-client/testing';
import { vi } from 'vitest';

/**
 * Replaces the browser's intersection observer with one that reports nothing
 * until told to. Undo it with `vi.unstubAllGlobals`.
 *
 * @returns A function that waits for a list's end and brings it into view.
 */
export function stubListEnd(): () => Promise<void> {
  const observers: ((isIntersecting: boolean) => void)[] = [];
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      /**
       * Keeps a way to report the observed element as in view.
       *
       * @param callback - The observer's callback.
       */
      constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
        observers.push((isIntersecting) => {
          callback([{ isIntersecting }]);
        });
      }
      observe = vi.fn();
      unobserve = vi.fn();
      disconnect = vi.fn();
    }
  );
  return async () => {
    await waitForListEndTrigger();
    act(() => {
      observers.at(-1)?.(true);
    });
    act(() => {
      observers.at(-1)?.(false);
    });
  };
}
