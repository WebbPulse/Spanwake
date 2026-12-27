/**
 * Supplies the projects client to the console's project screens.
 *
 * @packageDocumentation
 */

import { createContext, useContext } from 'react';
import type { ProjectsClient } from './client';

/** The projects client every project screen calls through. */
export const ProjectsClientContext = createContext<ProjectsClient | null>(null);

/**
 * Reads the projects client from context.
 *
 * @returns The client.
 * @throws Error when no provider is mounted.
 */
export function useProjectsClient(): ProjectsClient {
  const client = useContext(ProjectsClientContext);
  if (client === null) {
    throw new Error('ProjectsClientContext is not provided.');
  }
  return client;
}
