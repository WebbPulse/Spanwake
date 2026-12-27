/**
 * Keyboard movement through a list of focusable rows.
 *
 * @packageDocumentation
 */

import type { KeyboardEvent } from 'react';

/** The attribute that marks an element as one row of a navigable list. */
export const ROW_ATTRIBUTE = 'data-nav-row';

/**
 * Moves focus between the rows inside the handling element: ArrowDown and
 * `j` go to the next row, ArrowUp and `k` to the previous, Home and End to
 * the first and last.
 *
 * @param event - The keydown event from the list container.
 */
export function moveRowFocus(event: KeyboardEvent<HTMLElement>): void {
  const rows = Array.from(
    event.currentTarget.querySelectorAll<HTMLElement>(`[${ROW_ATTRIBUTE}]`)
  );
  if (rows.length === 0) {
    return;
  }
  const active = document.activeElement;
  const current = rows.findIndex((row) => row === active);
  let target: number;
  switch (event.key) {
    case 'ArrowDown':
    case 'j':
      target = current < 0 ? 0 : Math.min(current + 1, rows.length - 1);
      break;
    case 'ArrowUp':
    case 'k':
      target = current < 0 ? 0 : Math.max(current - 1, 0);
      break;
    case 'Home':
      target = 0;
      break;
    case 'End':
      target = rows.length - 1;
      break;
    default:
      return;
  }
  event.preventDefault();
  rows[target]?.focus();
}
