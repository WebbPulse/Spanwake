import { describe, expect, it } from 'vitest';
import {
  describeViolations,
  findComponentViolations,
  findStylesheetViolations,
} from './themeGuard';

const COMPONENTS = import.meta.glob<string>(
  ['./**/*.tsx', '!./**/*.test.tsx'],
  { query: '?raw', import: 'default', eager: true }
);

describe('findStylesheetViolations', () => {
  it('accepts values that come from tokens', () => {
    expect(
      findStylesheetViolations(
        [
          '.a {',
          '  color: var(--sw-text);',
          '  font: inherit;',
          '  font-size: var(--sw-text-sm);',
          '  border-radius: var(--sw-radius);',
          '  border-radius: 50%;',
          '}',
        ].join('\n')
      )
    ).toEqual([]);
  });

  it('flags every hard-coded colour, font and radius by line', () => {
    const found = findStylesheetViolations(
      [
        '.a {',
        '  color: #fff;',
        '  background: rgb(0 0 0 / 10%);',
        "  font-family: 'Inter';",
        '  font-size: 12px;',
        '  font: 12px serif;',
        '  border-radius: 4px;',
        '}',
      ].join('\n')
    );
    expect(found.map((entry) => [entry.line, entry.rule])).toEqual([
      [2, 'hex colour'],
      [3, 'colour function'],
      [4, 'font family'],
      [5, 'font size'],
      [6, 'font shorthand'],
      [7, 'radius'],
    ]);
  });
});

describe('findComponentViolations', () => {
  it('flags inline colours and hex strings', () => {
    expect(
      findComponentViolations(
        "<b style={{ color: 'red' }} />\nconst c = '#abcdef';"
      ).map((entry) => entry.line)
    ).toEqual([1, 2]);
  });

  it('allows inline layout such as positions and widths', () => {
    expect(
      findComponentViolations('<b style={{ left: `${x}%`, width: w }} />')
    ).toEqual([]);
  });
});

describe('describeViolations', () => {
  it('names the file, line and rule', () => {
    expect(
      describeViolations('a.css', [{ line: 3, rule: 'radius', text: 'x' }])
    ).toBe('a.css:3 radius belongs in theme.css: x');
  });
});

describe('components', () => {
  it('finds the components it guards', () => {
    expect(Object.keys(COMPONENTS)).toContain('./App.tsx');
  });

  for (const [path, source] of Object.entries(COMPONENTS)) {
    it(`${path} sets no colour, font or radius inline`, () => {
      expect(describeViolations(path, findComponentViolations(source))).toBe(
        ''
      );
    });
  }
});
