/**
 * The org's projects: pick one, or create one.
 *
 * @packageDocumentation
 */

import {
  useInfiniteList,
  type InfiniteListResult,
} from '@webbpulse/api-client/react';
import { useState, type FormEvent } from 'react';
import { useListOptions } from '../api/lists';
import { RouteLink } from '../navigation/RouteLink';
import type { ConsoleRoute } from '../navigation/route';
import { ListEnd, ListTotal } from '../ui/ListEnd';
import { useListSource } from '../ui/loadSource';
import { LoadView } from '../ui/LoadView';
import { ErrorNotice } from '../ui/Status';
import { useProjectsClient } from './context';
import { ProjectDetail } from './ProjectDetail';
import type { Project } from './schemas';
import { useAction } from './useAction';

/** Props for {@link ProjectsPage}. */
export interface ProjectsPageProps {
  /** The org whose projects to show. */
  readonly orgId: string;
  /** The selected project, or null. */
  readonly projectId: string | null;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Shows the projects screen for an org.
 *
 * @param props - The org, the selected project and the navigator.
 * @returns The page.
 */
export function ProjectsPage({
  orgId,
  projectId,
  navigate,
}: ProjectsPageProps) {
  return (
    <section className="sw-projects-page" data-testid="page-projects">
      <OrgProjects orgId={orgId} projectId={projectId} navigate={navigate} />
    </section>
  );
}

/** Props for {@link OrgProjects}. */
interface OrgProjectsProps {
  /** The org. */
  readonly orgId: string;
  /** The selected project, or null. */
  readonly projectId: string | null;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Lists an org's projects beside the selected one.
 *
 * @param props - The org, the selection and the navigator.
 * @returns The two-pane layout.
 */
function OrgProjects({ orgId, projectId, navigate }: OrgProjectsProps) {
  const client = useProjectsClient();
  const [name, setName] = useState('');
  const create = useAction();

  const projects = useInfiniteList({
    ...useListOptions<Project>(['projects', orgId], (cursor, signal) =>
      client.listProjects(orgId, cursor, signal)
    ),
    getKey: (project) => project.projectId,
  });

  /**
   * Creates a project and opens it.
   *
   * @param event - The form submission.
   */
  function onCreate(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const trimmed = name.trim();
    if (trimmed === '') {
      return;
    }
    create.run(async (signal) => {
      const project = await client.createProject(orgId, trimmed, signal);
      setName('');
      projects.refetch();
      navigate({ view: 'projects', projectId: project.projectId });
    });
  }

  return (
    <div className="sw-projects">
      <aside className="sw-projects__list" aria-labelledby="sw-projects-title">
        <h2 id="sw-projects-title">Projects</h2>
        <ProjectList
          projectId={projectId}
          projects={projects}
          navigate={navigate}
        />
        <form className="sw-search" onSubmit={onCreate}>
          <label className="sw-search__text">
            New project
            <input
              type="text"
              value={name}
              maxLength={100}
              required
              placeholder="checkout-api"
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          </label>
          <button type="submit" className="sw-button" disabled={create.pending}>
            {create.pending ? 'Creating' : 'Create project'}
          </button>
        </form>
        {create.error !== null && <ErrorNotice message={create.error} />}
      </aside>
      <div className="sw-projects__detail">
        {projectId === null ? (
          <p className="sw-empty">
            Choose a project to see its endpoints and ingest keys.
          </p>
        ) : (
          <ProjectDetail key={projectId} orgId={orgId} projectId={projectId} />
        )}
      </div>
    </div>
  );
}

/** Props for {@link ProjectList}. */
interface ProjectListProps {
  /** The selected project, or null. */
  readonly projectId: string | null;
  /** The listing. */
  readonly projects: InfiniteListResult<Project>;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Lists the org's projects as links.
 *
 * @param props - The listing and the selection.
 * @returns The list, or its loading, error or empty state.
 */
function ProjectList({ projectId, projects, navigate }: ProjectListProps) {
  const source = useListSource(projects);
  return (
    <LoadView
      source={source}
      label="Loading projects"
      empty={<p className="sw-empty">No projects yet. Create the first one.</p>}
    >
      {(items) => (
        <>
          <ListTotal list={projects} one="project" many="projects" />
          <ul className="sw-project-list" aria-label="Projects">
            {items.map((project) => (
              <li key={project.projectId}>
                <RouteLink
                  navigate={navigate}
                  to={{ view: 'projects', projectId: project.projectId }}
                  className={
                    project.projectId === projectId
                      ? 'sw-project-link sw-project-link--active'
                      : 'sw-project-link'
                  }
                >
                  {project.name}
                </RouteLink>
              </li>
            ))}
          </ul>
          <ListEnd list={projects} label="more projects" />
        </>
      )}
    </LoadView>
  );
}
