/**
 * Fake error groups and a stubbed error groups client for tests.
 *
 * @packageDocumentation
 */

import { vi } from 'vitest';
import type { ErrorGroupsClient } from '../errors/client';
import type {
  ErrorGroup,
  ErrorGroupDetail,
  ErrorGroupPage,
  StackFrame,
} from '../errors/schemas';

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
 * Builds an error group as its own page reads it.
 *
 * @param overrides - Fields to change.
 * @param sample - Fields of the latest event to change.
 * @returns The group.
 */
export function makeErrorDetail(
  overrides: Partial<ErrorGroupDetail> = {},
  sample: Partial<ErrorGroupDetail['sample']> = {}
): ErrorGroupDetail {
  return {
    ...makeErrorGroup(),
    sample: {
      timestamp: '2026-12-27T09:30:00.125Z',
      traceId: 'a'.repeat(32),
      spanId: '2'.repeat(16),
      service: 'checkout',
      environment: 'production',
      release: '1.4.2',
      message: 'The bank did not answer.',
      stacktrace: 'Traceback (most recent call last): raw text',
      frames: [
        makeFrame({ function: 'read', module: 'httpx', inApp: false }),
        makeFrame({ function: 'send', module: 'httpx', inApp: false }),
        makeFrame(),
        makeFrame({ function: 'run', module: 'uvicorn', inApp: false }),
      ],
      tags: { region: 'us-west-2' },
      ...sample,
    },
    releases: { values: [{ value: '1.4.2', count: 1200 }], other: 34 },
    environmentCounts: {
      values: [{ value: 'production', count: 1234 }],
      other: 0,
    },
    ...overrides,
  };
}

/**
 * Builds a stack frame, by default one of the tenant's own.
 *
 * @param overrides - Fields to change.
 * @returns The frame.
 */
export function makeFrame(overrides: Partial<StackFrame> = {}): StackFrame {
  return {
    module: 'payments.charge',
    function: 'charge_card',
    filename: 'payments/charge.py',
    lineno: 42,
    inApp: true,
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
    readGroup: vi.fn(unstubbed),
    readHourly: vi.fn(unstubbed),
    setState: vi.fn(unstubbed),
    ...overrides,
  };
}
