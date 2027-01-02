/**
 * Changes the state of several error groups, one request each, because the
 * API has no bulk route.
 *
 * @packageDocumentation
 */

import { classifyFailure } from '../api/failure';
import type { ErrorGroupsClient } from './client';
import type { ErrorGroup, ErrorState } from './schemas';

/** The most state changes in flight at once. */
export const BULK_CONCURRENCY = 4;

/** A group whose state could not be changed. */
export interface BulkFailure {
  /** The group. */
  readonly group: ErrorGroup;
  /** Why, in a sentence that is safe to show. */
  readonly message: string;
}

/** What a bulk change did. */
export interface BulkResult {
  /** The state asked for. */
  readonly state: ErrorState;
  /** The groups that changed, as the API answered them. */
  readonly updated: readonly ErrorGroup[];
  /** The groups that did not. */
  readonly failures: readonly BulkFailure[];
}

/**
 * Asks for a new state on every group and keeps going past failures.
 *
 * @param client - The error groups client.
 * @param orgId - The org the groups belong to.
 * @param groups - The groups to change.
 * @param state - The state to set.
 * @param signal - Stops further requests and cancels those in flight.
 * @returns The groups that changed and those that did not, in the order given.
 */
export async function changeStates(
  client: ErrorGroupsClient,
  orgId: string,
  groups: readonly ErrorGroup[],
  state: ErrorState,
  signal: AbortSignal
): Promise<BulkResult> {
  const updated = new Map<string, ErrorGroup>();
  const failed = new Map<string, string>();
  const queue = groups.values();

  /** Takes groups off the shared queue until it is empty. */
  async function work(): Promise<void> {
    for (const group of queue) {
      if (signal.aborted) {
        return;
      }
      try {
        updated.set(
          group.groupId,
          await client.setState(orgId, group.groupId, state, signal)
        );
      } catch (error) {
        failed.set(group.groupId, classifyFailure(error).message);
      }
    }
  }

  await Promise.all(Array.from({ length: BULK_CONCURRENCY }, work));
  return {
    state,
    updated: groups.flatMap((group) => updated.get(group.groupId) ?? []),
    failures: groups.flatMap((group) => {
      const message = failed.get(group.groupId);
      return message === undefined ? [] : [{ group, message }];
    }),
  };
}
