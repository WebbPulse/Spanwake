/**
 * Checks that the theme's chart and severity colours stand out from the
 * surfaces they are drawn on, in both the dark and the light scheme. The
 * build runs it over theme.css.
 *
 * @packageDocumentation
 */

/** The colour schemes theme.css defines. */
export type ColourScheme = 'dark' | 'light';

/** One token that does not stand out enough from a surface. */
export interface ContrastViolation {
  /** The scheme it fails in. */
  readonly scheme: ColourScheme;
  /** The foreground token, such as `--sw-sev-error`. */
  readonly token: string;
  /** The surface token, such as `--sw-bg`. */
  readonly surface: string;
  /** The ratio found, or null when a value is not a hex colour. */
  readonly ratio: number | null;
}

/** The WCAG 2.2 minimum for graphical objects (success criterion 1.4.11). */
export const MIN_GRAPHIC_CONTRAST = 3;

/** The prefixes of the tokens charts and severity labels draw with. */
const CHECKED_PREFIXES: readonly string[] = ['--sw-sev-', '--sw-chart-'];

/** The surfaces those tokens are drawn on. */
const SURFACES: readonly string[] = ['--sw-bg', '--sw-panel'];

/**
 * Reads the custom properties declared in a block of CSS.
 *
 * @param css - The CSS.
 * @returns Each property's raw value by name.
 */
function readProperties(css: string): ReadonlyMap<string, string> {
  const properties = new Map<string, string>();
  for (const match of css.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    const [, name, value] = match;
    if (name !== undefined && value !== undefined) {
      properties.set(name, value.trim());
    }
  }
  return properties;
}

/**
 * Picks the value a declaration takes in one scheme.
 *
 * @param value - The declared value.
 * @param scheme - The scheme.
 * @returns The matching half of a `light-dark()` value, or the value itself.
 */
function valueIn(value: string, scheme: ColourScheme): string {
  const [, light, dark] =
    /^light-dark\(\s*([^,]+?)\s*,\s*(.+?)\s*\)$/.exec(value) ?? [];
  if (light === undefined || dark === undefined) {
    return value;
  }
  return scheme === 'light' ? light : dark;
}

/**
 * Reads the custom properties each scheme ends up with.
 *
 * @param css - The text of theme.css, which gives a token that differs by
 *   scheme a `light-dark()` value.
 * @returns The properties of the dark scheme and of the light scheme.
 */
export function readSchemes(
  css: string
): Readonly<Record<ColourScheme, ReadonlyMap<string, string>>> {
  const declared = [...readProperties(css)];
  const read = (scheme: ColourScheme): ReadonlyMap<string, string> =>
    new Map(declared.map(([name, value]) => [name, valueIn(value, scheme)]));
  return { dark: read('dark'), light: read('light') };
}

/**
 * Follows `var()` references to a property's final value.
 *
 * @param name - The property.
 * @param properties - The scheme's properties.
 * @returns The value, or null when it is missing or refers in a loop.
 */
export function resolveToken(
  name: string,
  properties: ReadonlyMap<string, string>
): string | null {
  const seen = new Set<string>();
  let current = name;
  while (!seen.has(current)) {
    seen.add(current);
    const value = properties.get(current);
    if (value === undefined) {
      return null;
    }
    const reference = /^var\((--[\w-]+)\)$/.exec(value)?.[1];
    if (reference === undefined) {
      return value;
    }
    current = reference;
  }
  return null;
}

/**
 * Computes a hex colour's relative luminance.
 *
 * @param hex - A `#rgb` or `#rrggbb` colour.
 * @returns The luminance from 0 to 1, or null when the value is not one.
 */
function luminance(hex: string): number | null {
  const short = /^#([0-9a-f])([0-9a-f])([0-9a-f])$/i.exec(hex);
  const digits =
    short === null
      ? hex
      : `#${short
          .slice(1)
          .map((digit) => digit.repeat(2))
          .join('')}`;
  const full = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(digits);
  if (full === null) {
    return null;
  }
  const [red, green, blue] = full.slice(1).map((pair) => {
    const channel = Number.parseInt(pair, 16) / 255;
    return channel <= 0.03928
      ? channel / 12.92
      : ((channel + 0.055) / 1.055) ** 2.4;
  });
  if (red === undefined || green === undefined || blue === undefined) {
    return null;
  }
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

/**
 * Computes the WCAG contrast ratio between two hex colours.
 *
 * @param first - One colour.
 * @param second - The other.
 * @returns The ratio from 1 to 21, or null when either is not a hex colour.
 */
export function contrastRatio(first: string, second: string): number | null {
  const a = luminance(first);
  const b = luminance(second);
  if (a === null || b === null) {
    return null;
  }
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

/**
 * Finds chart and severity tokens that fall below the graphical contrast
 * minimum against the page or panel surface in either scheme.
 *
 * @param css - The text of theme.css.
 * @returns The violations, empty when every pair passes.
 */
export function findContrastViolations(
  css: string
): readonly ContrastViolation[] {
  const schemes = readSchemes(css);
  return (['dark', 'light'] as const).flatMap((scheme) => {
    const properties = schemes[scheme];
    const tokens = [...properties.keys()].filter((name) =>
      CHECKED_PREFIXES.some((prefix) => name.startsWith(prefix))
    );
    return tokens.flatMap((token) =>
      SURFACES.flatMap((surface) => {
        const foreground = resolveToken(token, properties);
        const background = resolveToken(surface, properties);
        const ratio =
          foreground === null || background === null
            ? null
            : contrastRatio(foreground, background);
        return ratio !== null && ratio >= MIN_GRAPHIC_CONTRAST
          ? []
          : [{ scheme, token, surface, ratio }];
      })
    );
  });
}

/**
 * Describes contrast violations for a build failure.
 *
 * @param violations - The violations.
 * @returns One line per violation.
 */
export function describeContrastViolations(
  violations: readonly ContrastViolation[]
): string {
  return violations
    .map(
      (entry) =>
        `theme.css ${entry.scheme}: ${entry.token} on ${entry.surface} ${
          entry.ratio === null
            ? 'is not a hex colour'
            : `has contrast ${entry.ratio.toFixed(2)}, below ${String(MIN_GRAPHIC_CONTRAST)}`
        }`
    )
    .join('\n');
}
