/**
 * Supplies the error groups client to the console's error screens.
 *
 * @packageDocumentation
 */

import { createContext, useContext } from 'react';
import type { ErrorGroupsClient } from './client';

/** The error groups client every error screen calls through. */
export const ErrorGroupsClientContext = createContext<ErrorGroupsClient | null>(
  null
);

/**
 * Reads the error groups client from context.
 *
 * @returns The client.
 * @throws Error when no provider is mounted.
 */
export function useErrorGroupsClient(): ErrorGroupsClient {
  const client = useContext(ErrorGroupsClientContext);
  if (client === null) {
    throw new Error('ErrorGroupsClientContext is not provided.');
  }
  return client;
}
