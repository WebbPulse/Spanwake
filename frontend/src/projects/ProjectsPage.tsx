/**
 * The org's projects: pick one, or create one.
 *
 * @packageDocumentation
 */

import { useMemo, useState, type FormEvent } from 'react';
import { usePagedQuery, type PagedState } from '../api/hooks';
import { RouteLink } from '../navigation/RouteLink';
import type { ConsoleRoute } from '../navigation/route';
import { ErrorNotice, Loading } from '../ui/Status';
import { useProjectsClient } from './context';
import { cursorSource } from './cursorSource';
import { ProjectDetail } from './ProjectDetail';
import type { Project } from './schemas';
import { useAction } from './useAction';

const ORG_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** Props for {@link ProjectsPage}. */
export interface ProjectsPageProps {
  /** The org whose projects to show, or null before one is chosen. */
  readonly orgId: string | null;
  /** The selected project, or null. */
  readonly projectId: string | null;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Shows the projects screen for the org the URL names.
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
      {orgId === null ? (
        <OrgPicker navigate={navigate} />
      ) : (
        <OrgProjects orgId={orgId} projectId={projectId} navigate={navigate} />
      )}
    </section>
  );
}

/** Props for {@link OrgPicker}. */
interface OrgPickerProps {
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Asks which org to open.
 *
 * @param props - The navigator.
 * @returns The org form.
 */
function OrgPicker({ navigate }: OrgPickerProps) {
  const [orgId, setOrgId] = useState('');
  const [invalid, setInvalid] = useState(false);

  /**
   * Opens the typed org.
   *
   * @param event - The form submission.
   */
  function onSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const trimmed = orgId.trim();
    const valid = ORG_ID_PATTERN.test(trimmed);
    setInvalid(!valid);
    if (valid) {
      navigate({ view: 'projects', orgId: trimmed, projectId: null });
    }
  }

  return (
    <>
      <h2>Projects</h2>
      <p className="sw-muted">Open an org to manage its projects and keys.</p>
      <form className="sw-search" onSubmit={onSubmit}>
        <label className="sw-search__text">
          Org id
          <input
            type="text"
            value={orgId}
            required
            onChange={(event) => {
              setOrgId(event.target.value);
            }}
          />
        </label>
        <button type="submit" className="sw-button">
          Open org
        </button>
      </form>
      {invalid && (
        <ErrorNotice message="An org id is letters, digits, dashes and underscores." />
      )}
    </>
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
  const [version, setVersion] = useState(0);
  const [name, setName] = useState('');
  const create = useAction();

  const source = useMemo(
    () =>
      cursorSource<Project>(version, (cursor, signal) =>
        client.listProjects(orgId, cursor, signal)
      ),
    [client, orgId, version]
  );
  const [projects, loadMore] = usePagedQuery(source);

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
      setVersion((current) => current + 1);
      navigate({ view: 'projects', orgId, projectId: project.projectId });
    });
  }

  return (
    <div className="sw-projects">
      <aside className="sw-projects__list" aria-labelledby="sw-projects-title">
        <h2 id="sw-projects-title">Projects</h2>
        <ProjectList
          orgId={orgId}
          projectId={projectId}
          projects={projects}
          loadMore={loadMore}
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
  /** The org. */
  readonly orgId: string;
  /** The selected project, or null. */
  readonly projectId: string | null;
  /** The listing's state. */
  readonly projects: PagedState<Project>;
  /** Loads the next page. */
  readonly loadMore: () => void;
  /** Pushes a route onto the history. */
  readonly navigate: (route: ConsoleRoute) => void;
}

/**
 * Lists the org's projects as links.
 *
 * @param props - The listing and the selection.
 * @returns The list, or its loading, error or empty state.
 */
function ProjectList({
  orgId,
  projectId,
  projects,
  loadMore,
  navigate,
}: ProjectListProps) {
  if (projects.status === 'idle' || projects.status === 'loading') {
    return <Loading label="Loading projects" />;
  }
  if (projects.status === 'error') {
    return <ErrorNotice message={projects.message} />;
  }
  if (projects.items.length === 0) {
    return <p className="sw-empty">No projects yet. Create the first one.</p>;
  }
  return (
    <>
      <ul className="sw-project-list" aria-label="Projects">
        {projects.items.map((project) => (
          <li key={project.projectId}>
            <RouteLink
              navigate={navigate}
              to={{ view: 'projects', orgId, projectId: project.projectId }}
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
      {projects.moreError !== null && (
        <ErrorNotice message={projects.moreError} />
      )}
      {projects.hasMore && (
        <button
          type="button"
          className="sw-button sw-button--quiet"
          disabled={projects.loadingMore}
          onClick={loadMore}
        >
          {projects.loadingMore
            ? 'Loading more projects'
            : 'Load more projects'}
        </button>
      )}
    </>
  );
}
