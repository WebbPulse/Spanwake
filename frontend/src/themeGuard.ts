/**
 * Rules that keep colours, fonts and radii in theme.css, so a rebrand edits
 * one file. The build runs them over every stylesheet and the unit tests run
 * them over every component.
 *
 * @packageDocumentation
 */

/** One line that hard-codes a value the theme owns. */
export interface TokenViolation {
  /** The line number, counted from 1. */
  readonly line: number;
  /** The rule it breaks, such as `hex colour`. */
  readonly rule: string;
  /** The line, trimmed. */
  readonly text: string;
}

/** A named pattern a line must not match. */
type TokenRule = readonly [name: string, pattern: RegExp];

/** What a stylesheet other than theme.css must not contain. */
const STYLESHEET_RULES: readonly TokenRule[] = [
  ['hex colour', /#[0-9a-f]{3,8}\b/i],
  ['colour function', /\b(?:rgba?|hsla?|oklch|oklab|lab|lch)\(/i],
  ['font family', /font-family:(?!\s*(?:var\(|inherit))/],
  ['font shorthand', /\bfont:(?!\s*(?:inherit|var\())/],
  ['font size', /font-size:(?!\s*(?:var\(|inherit))/],
  ['radius', /border-radius:(?!\s*(?:var\(|0;|50%))/],
];

/** What a component must not set inline. */
const COMPONENT_RULES: readonly TokenRule[] = [
  [
    'inline colour, font or radius',
    /\b(?:color|background|backgroundColor|fontFamily|fontSize|borderRadius|fill|stroke)\s*:/,
  ],
  ['hex colour', /['"`]#[0-9a-f]{3,8}['"`]/i],
];

/**
 * Lists the lines of a source file that break any of the rules.
 *
 * @param source - The file's text.
 * @param rules - The rules to apply.
 * @returns One violation per broken rule per line.
 */
function findViolations(
  source: string,
  rules: readonly TokenRule[]
): readonly TokenViolation[] {
  return source.split('\n').flatMap((raw, index) => {
    const text = raw.trim();
    return rules
      .filter(([, pattern]) => pattern.test(text))
      .map(([rule]) => ({ line: index + 1, rule, text }));
  });
}

/**
 * Finds hard-coded colours, fonts, font sizes and radii in a stylesheet.
 *
 * @param source - The stylesheet's text.
 * @returns The violations, empty when every value comes from a token.
 */
export function findStylesheetViolations(
  source: string
): readonly TokenViolation[] {
  return findViolations(source, STYLESHEET_RULES);
}

/**
 * Finds colours, fonts and radii a component sets inline.
 *
 * @param source - The component's text.
 * @returns The violations, empty when styling stays in CSS.
 */
export function findComponentViolations(
  source: string
): readonly TokenViolation[] {
  return findViolations(source, COMPONENT_RULES);
}

/**
 * Describes violations for a build or test failure.
 *
 * @param file - The file they came from.
 * @param violations - The violations.
 * @returns One line per violation.
 */
export function describeViolations(
  file: string,
  violations: readonly TokenViolation[]
): string {
  return violations
    .map(
      (entry) =>
        `${file}:${String(entry.line)} ${entry.rule} belongs in theme.css: ${entry.text}`
    )
    .join('\n');
}
