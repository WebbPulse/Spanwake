/**
 * Small, cast-free decoders that validate untrusted JSON at the API boundary.
 *
 * @packageDocumentation
 */

/** Raised when a response does not match the shape the console expects. */
export class DecodeError extends Error {
  /** The dotted path of the value that failed, such as `$.items[2].body`. */
  readonly path: string;

  /**
   * Creates the error.
   *
   * @param path - Where in the document the value failed.
   * @param expected - What the decoder wanted there.
   */
  constructor(path: string, expected: string) {
    super(`Expected ${expected} at ${path}.`);
    this.name = 'DecodeError';
    this.path = path;
  }
}

/**
 * Turns an unknown value into a `T`, or throws a {@link DecodeError}.
 *
 * @template T - The decoded type.
 */
export type Decoder<T> = (value: unknown, path: string) => T;

/** Reads one field of an object with a decoder. */
export type FieldReader = <T>(key: string, decoder: Decoder<T>) => T;

/**
 * Reports whether a value is a plain JSON object.
 *
 * @param value - The value to test.
 * @returns True for a non-null, non-array object.
 */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Decodes a string.
 *
 * @param value - The value to decode.
 * @param path - Where it sits in the document.
 * @returns The string.
 * @throws DecodeError when it is not a string.
 */
export const string: Decoder<string> = (value, path) => {
  if (typeof value !== 'string') {
    throw new DecodeError(path, 'a string');
  }
  return value;
};

/**
 * Decodes a finite number.
 *
 * @param value - The value to decode.
 * @param path - Where it sits in the document.
 * @returns The number.
 * @throws DecodeError when it is not a finite number.
 */
export const number: Decoder<number> = (value, path) => {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new DecodeError(path, 'a number');
  }
  return value;
};

/**
 * Decodes a boolean.
 *
 * @param value - The value to decode.
 * @param path - Where it sits in the document.
 * @returns The boolean.
 * @throws DecodeError when it is not a boolean.
 */
export const boolean: Decoder<boolean> = (value, path) => {
  if (typeof value !== 'boolean') {
    throw new DecodeError(path, 'a boolean');
  }
  return value;
};

/**
 * Decodes a string, or null when the value is null or absent.
 *
 * @param value - The value to decode.
 * @param path - Where it sits in the document.
 * @returns The string or null.
 * @throws DecodeError when it is present and not a string.
 */
export const nullableString: Decoder<string | null> = (value, path) =>
  value === null || value === undefined ? null : string(value, path);

/**
 * Decodes an object whose values are all strings.
 *
 * @param value - The value to decode.
 * @param path - Where it sits in the document.
 * @returns A fresh string map.
 * @throws DecodeError when it is not an object of strings.
 */
export const stringRecord: Decoder<Readonly<Record<string, string>>> = (
  value,
  path
) => {
  if (!isRecord(value)) {
    throw new DecodeError(path, 'an object');
  }
  const result: Record<string, string> = {};
  for (const [key, entry] of Object.entries(value)) {
    result[key] = string(entry, `${path}.${key}`);
  }
  return result;
};

/**
 * Builds a decoder that substitutes a fallback when the value is absent.
 *
 * @param decoder - The decoder for a present value.
 * @param fallback - The value used when the field is missing.
 * @returns The defaulting decoder.
 */
export function withDefault<T>(decoder: Decoder<T>, fallback: T): Decoder<T> {
  return (value, path) =>
    value === undefined ? fallback : decoder(value, path);
}

/**
 * Builds a decoder that accepts exactly one of the given strings.
 *
 * @param values - The allowed strings.
 * @returns The decoder.
 */
export function oneOf<const T extends readonly string[]>(
  values: T
): Decoder<T[number]> {
  return (value, path) => {
    const match = values.find((candidate) => candidate === value);
    if (match === undefined) {
      throw new DecodeError(path, `one of ${values.join(', ')}`);
    }
    return match;
  };
}

/**
 * Builds a decoder for an array whose items each pass `item`.
 *
 * @param item - The decoder for one item.
 * @returns The array decoder.
 */
export function array<T>(item: Decoder<T>): Decoder<readonly T[]> {
  return (value, path) => {
    if (!Array.isArray(value)) {
      throw new DecodeError(path, 'an array');
    }
    return value.map((entry: unknown, index) =>
      item(entry, `${path}[${index}]`)
    );
  };
}

/**
 * Builds a decoder for an object, read field by field through `build`.
 *
 * @param build - Reads the fields it needs and returns the decoded value.
 * @returns The object decoder.
 */
export function object<T>(build: (field: FieldReader) => T): Decoder<T> {
  return (value, path) => {
    if (!isRecord(value)) {
      throw new DecodeError(path, 'an object');
    }
    return build((key, decoder) => decoder(value[key], `${path}.${key}`));
  };
}

/**
 * Runs a decoder over a whole document.
 *
 * @param decoder - The decoder to run.
 * @param value - The parsed JSON.
 * @returns The decoded value.
 * @throws DecodeError when the document does not match.
 */
export function decode<T>(decoder: Decoder<T>, value: unknown): T {
  return decoder(value, '$');
}

/**
 * Builds a decoder that accepts null or a value `decoder` accepts.
 *
 * @param decoder - The decoder for a present value.
 * @returns The decoder.
 */
export function nullable<T>(decoder: Decoder<T>): Decoder<T | null> {
  return (value, path) => (value === null ? null : decoder(value, path));
}

/**
 * Accepts an empty body, such as a 204 response's.
 *
 * @param value - The parsed body.
 * @param path - Where the value sits, for the error.
 * @returns Null.
 * @throws DecodeError when a body is present.
 */
export const empty: Decoder<null> = (value, path) => {
  if (value !== null) {
    throw new DecodeError(path, 'an empty body');
  }
  return null;
};
