import { describe, expect, it } from 'vitest';
import { FAKE_SECRET, makeKey } from '../test/projectFixtures';
import { maskedDsn, maskKey, renderDsn, servesDsn } from './dsn';

const TEMPLATE = 'https://{public_key}@ingest.example.test/42';

describe('DSN rendering', () => {
  it('puts the plaintext key where the template says', () => {
    expect(renderDsn(TEMPLATE, FAKE_SECRET)).toBe(
      `https://${FAKE_SECRET}@ingest.example.test/42`
    );
  });

  it('masks a listed key so only its prefix shows', () => {
    const key = makeKey({ prefix: 'feedfa' });

    expect(maskKey(key)).toBe('feedfa••••••••');
    expect(maskedDsn(TEMPLATE, key)).toBe(
      'https://feedfa••••••••@ingest.example.test/42'
    );
    expect(maskedDsn(TEMPLATE, key)).not.toContain(FAKE_SECRET);
  });

  it('offers a DSN only for hex keys', () => {
    expect(servesDsn(makeKey({ keyFormat: 'hex32' }))).toBe(true);
    expect(servesDsn(makeKey({ keyFormat: 'prefixed' }))).toBe(false);
  });
});
