import { describe, expect, it } from 'vitest';
import { makeFrame } from '../test/errorFixtures';
import { framePlace, frameRuns } from './frames';

describe('frameRuns', () => {
  it('groups neighbouring frames by whose code they are, in order', () => {
    const library = makeFrame({ inApp: false });
    const app = makeFrame();

    expect(frameRuns([library, library, app, library])).toEqual([
      { inApp: false, start: 0, frames: [library, library] },
      { inApp: true, start: 2, frames: [app] },
      { inApp: false, start: 3, frames: [library] },
    ]);
    expect(frameRuns([])).toEqual([]);
  });
});

describe('framePlace', () => {
  it('leaves out what is unknown', () => {
    expect(framePlace(makeFrame())).toBe(
      'payments/charge.py:42 in payments.charge'
    );
    expect(framePlace(makeFrame({ lineno: null, module: '' }))).toBe(
      'payments/charge.py'
    );
    expect(framePlace(makeFrame({ filename: '' }))).toBe('payments.charge');
  });
});
