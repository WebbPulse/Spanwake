/**
 * Fake error groups and a stubbed error groups client for tests.
 *
 * @packageDocumentation
 */

import { vi } from 'vitest';
import type { ErrorGroupsClient } from '../errors/client';
import type { ErrorGroup, ErrorGroupPage } from '../errors/schemas';

/**
 * Builds an error group.
 *
 * @param overrides - Fields to change.
 * @returns The group.
 */
export function makeErrorGroup(
  overrides: Partial<ErrorGroup> = {}
): ErrorGroup {
  return {
    groupId: '1'.repeat(32),
    title: 'TimeoutError: The bank did not answer.',
    culprit: 'payments.charge in charge_card',
    state: 'unresolved',
    eventCount: 1234,
    firstSeen: '2026-12-20T10:00:00Z',
    lastSeen: '2026-12-27T09:30:00Z',
    services: ['checkout'],
    environments: ['production'],
    ...overrides,
  };
}

/**
 * Builds a page of error groups, by default the only one.
 *
 * @param items - The groups.
 * @param overrides - Fields to change.
 * @returns The page.
 */
export function makeErrorPage(
  items: readonly ErrorGroup[],
  overrides: Partial<ErrorGroupPage> = {}
): ErrorGroupPage {
  return {
    items,
    nextCursor: null,
    total: items.length,
    totalIsLowerBound: false,
    ...overrides,
  };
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
 * Builds an error groups client whose calls are mocks, rejecting unless
 * stubbed.
 *
 * @param overrides - The methods the test stubs.
 * @returns The client.
 */
export function makeErrorsClient(
  overrides: Partial<ErrorGroupsClient> = {}
): ErrorGroupsClient {
  return {
    listGroups: vi.fn(unstubbed),
    readHourly: vi.fn(unstubbed),
    setState: vi.fn(unstubbed),
    ...overrides,
  };
}
