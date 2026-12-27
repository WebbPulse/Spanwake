/**
 * Fake projects and keys for the project screens' tests. Every value is
 * obviously fake and never a real key or DSN.
 *
 * @packageDocumentation
 */

import { vi } from 'vitest';
import type { ProjectsClient } from '../projects/client';
import type { IngestKey, MintedKey, Project } from '../projects/schemas';

/** A fake hex secret, shaped like an ingest key. */
export const FAKE_SECRET = 'feedface'.repeat(4);

/**
 * Builds a project.
 *
 * @param overrides - Fields to change.
 * @returns The project.
 */
export function makeProject(overrides: Partial<Project> = {}): Project {
  return {
    projectId: 'prj_checkout',
    name: 'checkout-api',
    sentryProjectId: 42,
    dailyQuotaBytes: null,
    createdAt: '2026-12-20T10:00:00Z',
    otlpEndpoint: 'https://ingest.example.test',
    dsnTemplate: 'https://{public_key}@ingest.example.test/42',
    ...overrides,
  };
}

/**
 * Builds a listed key.
 *
 * @param overrides - Fields to change.
 * @returns The key.
 */
export function makeKey(overrides: Partial<IngestKey> = {}): IngestKey {
  return {
    keyId: 'key_1',
    name: 'production-web',
    prefix: 'feedfa',
    keyFormat: 'hex32',
    scopes: ['ingest:write'],
    createdAt: '2026-12-21T09:30:00Z',
    expiresAt: null,
    lastUsedAt: '',
    revokedAt: '',
    ...overrides,
  };
}

/**
 * Builds a key at the moment it is minted.
 *
 * @param overrides - Fields to change.
 * @returns The minted key.
 */
export function makeMinted(overrides: Partial<MintedKey> = {}): MintedKey {
  return { ...makeKey(), secret: FAKE_SECRET, ...overrides };
}

/**
 * Rejects a call the test did not stub.
 *
 * @returns A rejected promise.
 */
function unstubbed(): Promise<never> {
  return Promise.reject(new Error('This call is not stubbed.'));
}

/**
 * Builds a projects client whose calls are mocks, rejecting unless stubbed.
 *
 * @param overrides - The methods the test stubs.
 * @returns The client.
 */
export function makeProjectsClient(
  overrides: Partial<ProjectsClient> = {}
): ProjectsClient {
  return {
    listProjects: vi.fn(unstubbed),
    getProject: vi.fn(unstubbed),
    createProject: vi.fn(unstubbed),
    listKeys: vi.fn(unstubbed),
    mintKey: vi.fn(unstubbed),
    rotateKey: vi.fn(unstubbed),
    revokeKey: vi.fn(unstubbed),
    ...overrides,
  };
}
