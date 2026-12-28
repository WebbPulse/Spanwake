/**
 * Groups a stack's frames so the tenant's own code stands out from the
 * libraries it calls.
 *
 * @packageDocumentation
 */

import type { StackFrame } from './schemas';

/** Neighbouring frames that are all the tenant's code, or all a library's. */
export interface FrameRun {
  /** Whether they are the tenant's code. */
  readonly inApp: boolean;
  /** Where the first one sits in the stack. */
  readonly start: number;
  /** The frames, in stack order. */
  readonly frames: readonly StackFrame[];
}

/**
 * Splits a stack into runs of the tenant's code and of library code.
 *
 * @param frames - The stack, innermost call first.
 * @returns The runs, in stack order.
 */
export function frameRuns(frames: readonly StackFrame[]): readonly FrameRun[] {
  const runs: { inApp: boolean; start: number; frames: StackFrame[] }[] = [];
  frames.forEach((frame, index) => {
    const last = runs.at(-1);
    if (last?.inApp === frame.inApp) {
      last.frames.push(frame);
    } else {
      runs.push({ inApp: frame.inApp, start: index, frames: [frame] });
    }
  });
  return runs;
}

/**
 * Says where a frame's code is.
 *
 * @param frame - The frame.
 * @returns The file and line, then the module, leaving out what is unknown.
 */
export function framePlace(frame: StackFrame): string {
  const line = frame.lineno === null ? '' : `:${String(frame.lineno)}`;
  const file = frame.filename === '' ? '' : `${frame.filename}${line}`;
  return [file, frame.module].filter((part) => part !== '').join(' in ');
}
