import { describe, expect, it } from 'vitest';
import {
  array,
  decode,
  DecodeError,
  nullableString,
  number,
  object,
  oneOf,
  string,
  stringRecord,
  withDefault,
} from './decode';

describe('decoders', () => {
  it('decodes an object field by field with defaults', () => {
    const decoder = object((field) => ({
      name: field('name', string),
      count: field('count', number),
      kind: field('kind', withDefault(oneOf(['a', 'b'] as const), 'a')),
      tags: field('tags', array(string)),
      note: field('note', nullableString),
      attrs: field('attrs', stringRecord),
    }));

    expect(
      decode(decoder, {
        name: 'x',
        count: 2,
        tags: ['t'],
        note: null,
        attrs: { k: 'v' },
      })
    ).toEqual({
      name: 'x',
      count: 2,
      kind: 'a',
      tags: ['t'],
      note: null,
      attrs: { k: 'v' },
    });
  });

  it('names the path of the first bad value', () => {
    const decoder = object((field) => ({
      items: field('items', array(object((inner) => inner('body', string)))),
    }));

    expect(() =>
      decode(decoder, { items: [{ body: 'ok' }, { body: 3 }] })
    ).toThrow(new DecodeError('$.items[1].body', 'a string'));
  });

  it('refuses values outside a closed set', () => {
    expect(() => decode(oneOf(['queued', 'running'] as const), 'done')).toThrow(
      DecodeError
    );
  });

  it('refuses non-finite numbers, non-objects and non-string map values', () => {
    expect(() => decode(number, Number.NaN)).toThrow(DecodeError);
    expect(() => decode(stringRecord, ['a'])).toThrow(DecodeError);
    expect(() => decode(stringRecord, { a: 1 })).toThrow(
      new DecodeError('$.a', 'a string')
    );
  });
});
