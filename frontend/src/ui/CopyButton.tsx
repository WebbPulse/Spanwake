/**
 * A button that copies a value to the clipboard and says when it has.
 *
 * @packageDocumentation
 */

import { useState } from 'react';

/** Props for {@link CopyButton}. */
export interface CopyButtonProps {
  /** The text to copy. */
  readonly value: string;
  /** What is being copied, for the button's accessible name. */
  readonly label: string;
}

/**
 * Copies `value` on click.
 *
 * @param props - The value and its label.
 * @returns The button.
 */
export function CopyButton({ value, label }: CopyButtonProps) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');

  /** Writes the value to the clipboard and records the outcome. */
  function copy(): void {
    navigator.clipboard.writeText(value).then(
      () => {
        setState('copied');
      },
      () => {
        setState('failed');
      }
    );
  }

  return (
    <button
      type="button"
      className="sw-copy"
      aria-label={`Copy ${label}`}
      onClick={copy}
    >
      {state === 'copied'
        ? 'Copied'
        : state === 'failed'
          ? 'Copy failed'
          : 'Copy'}
    </button>
  );
}
