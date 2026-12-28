import { describe, expect, it } from 'vitest';
import { contrastRatio, readSchemes, resolveToken } from './themeContrast';
import theme from './theme.css?raw';

const MIN_TEXT_CONTRAST = 4.5;

const SURFACES = ['--sw-bg', '--sw-panel', '--sw-raised', '--sw-error-bg'];

const TEXT_TOKENS = [
  '--sw-text',
  '--sw-muted',
  '--sw-accent',
  '--sw-sev-fatal',
  '--sw-sev-error',
  '--sw-sev-warn',
  '--sw-sev-info',
  '--sw-sev-debug',
  '--sw-sev-trace',
  '--sw-sev-other',
];

const TEXT_PAIRS: readonly (readonly [text: string, surface: string])[] = [
  ...TEXT_TOKENS.flatMap((text) =>
    SURFACES.map((surface) => [text, surface] as const)
  ),
  ['--sw-text', '--sw-topbar'],
  ['--sw-muted', '--sw-topbar'],
  ['--sw-on-accent', '--sw-accent'],
  ['--sw-on-accent', '--sw-error'],
  ['--sw-on-block', '--sw-block'],
  ['--sw-on-primary', '--sw-primary'],
];

describe('theme.css', () => {
  for (const scheme of ['dark', 'light'] as const) {
    it(`gives every ${scheme} text pair AA contrast`, () => {
      const properties = readSchemes(theme)[scheme];
      const failures = TEXT_PAIRS.flatMap(([text, surface]) => {
        const ratio = contrastRatio(
          resolveToken(text, properties) ?? '',
          resolveToken(surface, properties) ?? ''
        );
        return ratio !== null && ratio >= MIN_TEXT_CONTRAST
          ? []
          : [`${text} on ${surface}: ${String(ratio)}`];
      });

      expect(failures).toEqual([]);
    });
  }

  it('loads every font and print from the bundle', () => {
    const sources = [...theme.matchAll(/url\(\s*['"]?([^'")]+)/g)].map(
      (match) => match[1] ?? ''
    );
    const fonts = sources.filter((source) =>
      source.startsWith('./assets/fonts/')
    );

    expect(fonts).toHaveLength(4);
    expect(
      new Set(sources.filter((source) => !fonts.includes(source)))
    ).toEqual(
      new Set([
        './assets/brand/slack-water.svg',
        './assets/brand/wake-header.svg',
        './assets/brand/wake-scene.svg',
        './assets/brand/wake-strip.svg',
      ])
    );
  });
});
