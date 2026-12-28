import { describe, expect, it } from 'vitest';
import {
  contrastRatio,
  describeContrastViolations,
  findContrastViolations,
  readSchemes,
  resolveToken,
} from './themeContrast';

const THEME = `:root {
  --sw-sev-error: var(--sw-error);
  --sw-chart-bar: var(--sw-accent);
  --sw-bg: light-dark(#ffffff, #000000);
  --sw-panel: light-dark(#fafafa, #111111);
  --sw-error: light-dark(#cc0000, #ff6666);
  --sw-accent: light-dark(#007777, #33cccc);
}`;

describe('theme contrast', () => {
  it('computes WCAG contrast ratios', () => {
    expect(contrastRatio('#000000', '#ffffff')).toBeCloseTo(21);
    expect(contrastRatio('#fff', '#ffffff')).toBe(1);
    expect(contrastRatio('#777777', '#ffffff')).toBeCloseTo(4.48, 2);
    expect(contrastRatio('red', '#ffffff')).toBeNull();
  });

  it('reads each scheme’s half of light-dark() and follows var()', () => {
    const schemes = readSchemes(THEME);

    expect(resolveToken('--sw-sev-error', schemes.dark)).toBe('#ff6666');
    expect(resolveToken('--sw-sev-error', schemes.light)).toBe('#cc0000');
    expect(resolveToken('--sw-missing', schemes.light)).toBeNull();
    expect(resolveToken('--a', new Map([['--a', 'var(--a)']]))).toBeNull();
  });

  it('passes chart and severity colours that stand out in both schemes', () => {
    expect(findContrastViolations(THEME)).toEqual([]);
  });

  it('flags a colour that fades into the light surface', () => {
    const faded = THEME.replace('light-dark(#007777,', 'light-dark(#dddddd,');

    const violations = findContrastViolations(faded);

    expect(
      violations.map((entry) => [entry.scheme, entry.token, entry.surface])
    ).toEqual([
      ['light', '--sw-chart-bar', '--sw-bg'],
      ['light', '--sw-chart-bar', '--sw-panel'],
    ]);
    expect(describeContrastViolations(violations)).toMatch(
      /^theme\.css light: --sw-chart-bar on --sw-bg has contrast 1\.\d\d, below 3$/m
    );
  });

  it('flags a token that does not resolve to a hex colour', () => {
    const violations = findContrastViolations(
      ':root { --sw-sev-info: var(--sw-nowhere); --sw-bg: #000; --sw-panel: #000; }'
    );

    expect(describeContrastViolations(violations)).toContain(
      'theme.css dark: --sw-sev-info on --sw-bg is not a hex colour'
    );
  });
});
