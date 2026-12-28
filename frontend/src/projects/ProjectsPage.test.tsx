import { fireEvent, render, screen, within } from '@testing-library/react';
import {
  createPendingGate,
  expectNoPlaceholderWhilePending,
} from '@webbpulse/vitest-config/pending';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import { stubListEnd } from '../test/listEnd';
import {
  FAKE_SECRET,
  makeKey,
  makeMinted,
  makeProject,
  makeProjectsClient,
} from '../test/projectFixtures';
import type { ProjectsClient } from './client';
import { ProjectsClientContext } from './context';
import { ProjectsPage } from './ProjectsPage';
import type { CursorPage, IngestKey, Project } from './schemas';

const DSN = `https://${FAKE_SECRET}@ingest.example.test/42`;

/**
 * Wraps the page in a projects client.
 *
 * @param client - The client to provide.
 * @returns A wrapper component.
 */
function withClient(client: ProjectsClient) {
  return function Wrapper({ children }: { readonly children: ReactNode }) {
    return (
      <ProjectsClientContext value={client}>{children}</ProjectsClientContext>
    );
  };
}

/**
 * Builds a client with one project whose key listing answers in turn.
 *
 * @param keyPages - The key listing's answers, the last repeating.
 * @param overrides - Further stubs.
 * @returns The client.
 */
function projectClient(
  keyPages: readonly (readonly IngestKey[])[],
  overrides: Partial<ProjectsClient> = {}
): ProjectsClient {
  let call = 0;
  return makeProjectsClient({
    listProjects: vi.fn(() =>
      Promise.resolve({ items: [makeProject()], nextCursor: null })
    ),
    getProject: vi.fn(() => Promise.resolve(makeProject())),
    listKeys: vi.fn(() => {
      const items = keyPages[Math.min(call, keyPages.length - 1)] ?? [];
      call += 1;
      return Promise.resolve({ items, nextCursor: null });
    }),
    ...overrides,
  });
}

/**
 * Renders the page on the checkout project.
 *
 * @param client - The projects client.
 * @returns The navigate mock.
 */
function renderProject(client: ProjectsClient) {
  const navigate = vi.fn();
  render(
    <ProjectsPage orgId="org_1" projectId="prj_checkout" navigate={navigate} />,
    { wrapper: withClient(client) }
  );
  return navigate;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('ProjectsPage', () => {
  it('shows a loading state, never empty text, while projects load', async () => {
    const gate = createPendingGate<CursorPage<Project>>();
    const client = makeProjectsClient({
      listProjects: vi.fn(() => gate.promise),
    });

    await expectNoPlaceholderWhilePending(
      <ProjectsPage orgId="org_1" projectId={null} navigate={vi.fn()} />,
      {
        pending: [gate],
        extraText: ['No projects yet. Create the first one.'],
        renderOptions: { wrapper: withClient(client) },
      }
    );

    expect(
      screen.getByRole('status', { name: 'Loading projects' })
    ).toBeVisible();
  });

  it('says so when the org has no projects', async () => {
    const client = makeProjectsClient({
      listProjects: vi.fn(() =>
        Promise.resolve({ items: [], nextCursor: null })
      ),
    });
    render(<ProjectsPage orgId="org_1" projectId={null} navigate={vi.fn()} />, {
      wrapper: withClient(client),
    });

    expect(
      await screen.findByText('No projects yet. Create the first one.')
    ).toBeVisible();
  });

  it('counts projects as a lower bound until the last page is read', async () => {
    const reachEnd = stubListEnd();
    const client = makeProjectsClient({
      listProjects: vi.fn((_orgId: string, cursor: string | null) =>
        Promise.resolve(
          cursor === null
            ? { items: [makeProject()], nextCursor: 'c2' }
            : {
                items: [
                  makeProject({ projectId: 'prj_2', name: 'search-api' }),
                ],
                nextCursor: null,
              }
        )
      ),
    });
    render(<ProjectsPage orgId="org_1" projectId={null} navigate={vi.fn()} />, {
      wrapper: withClient(client),
    });

    expect(await screen.findByText('1+ projects')).toBeVisible();
    await reachEnd();

    expect(await screen.findByText('search-api')).toBeVisible();
    expect(screen.getByText('2 projects')).toBeVisible();
    expect(screen.queryByTestId('list-end')).not.toBeInTheDocument();
  });

  it('reads further keys at the end of the list', async () => {
    const reachEnd = stubListEnd();
    renderProject(
      projectClient([], {
        listKeys: vi.fn((_orgId: string, _project: string, cursor) =>
          Promise.resolve(
            cursor === null
              ? { items: [makeKey({ name: 'first' })], nextCursor: 'c2' }
              : {
                  items: [makeKey({ keyId: 'key_2', name: 'second' })],
                  nextCursor: null,
                }
          )
        ),
      })
    );

    expect(await screen.findByText('1+ keys')).toBeVisible();
    await reachEnd();

    expect(await screen.findByText('second')).toBeVisible();
    expect(screen.getByText('2 keys')).toBeVisible();
  });

  it('creates a project and opens it', async () => {
    const client = makeProjectsClient({
      listProjects: vi.fn(() =>
        Promise.resolve({ items: [], nextCursor: null })
      ),
      createProject: vi.fn(() =>
        Promise.resolve(makeProject({ projectId: 'prj_new', name: 'new-api' }))
      ),
    });
    const navigate = vi.fn();
    render(
      <ProjectsPage orgId="org_1" projectId={null} navigate={navigate} />,
      {
        wrapper: withClient(client),
      }
    );

    fireEvent.change(await screen.findByLabelText('New project'), {
      target: { value: 'new-api' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Create project' }));

    await vi.waitFor(() => {
      expect(navigate).toHaveBeenCalledWith({
        view: 'projects',
        projectId: 'prj_new',
      });
    });
    expect(client.createProject).toHaveBeenCalledWith(
      'org_1',
      'new-api',
      expect.any(AbortSignal)
    );
  });

  it('shows the OTLP endpoint and lists keys masked, never in full', async () => {
    renderProject(projectClient([[makeKey()]]));

    expect(await screen.findByTestId('otlp-endpoint')).toHaveTextContent(
      'https://ingest.example.test'
    );
    const keys = await screen.findByRole('list', { name: 'Ingest keys' });
    expect(
      within(keys).getByText('Masked DSN:').parentElement
    ).toHaveTextContent('https://feedfa••••••••@ingest.example.test/42');
    expect(document.body).not.toHaveTextContent(FAKE_SECRET);
  });

  it('shows a minted key and its DSN once, then forgets them', async () => {
    const client = projectClient([[], [makeKey()]], {
      mintKey: vi.fn(() => Promise.resolve(makeMinted())),
    });
    renderProject(client);

    fireEvent.change(await screen.findByLabelText('Key name'), {
      target: { value: 'production-web' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Mint key' }));

    const reveal = await screen.findByTestId('one-time-key');
    expect(within(reveal).getByTestId('secret-key')).toHaveTextContent(
      FAKE_SECRET
    );
    expect(within(reveal).getByTestId('secret-dsn')).toHaveTextContent(DSN);
    expect(
      within(reveal).getByText(`Authorization: Bearer ${FAKE_SECRET}`)
    ).toBeVisible();
    expect(client.mintKey).toHaveBeenCalledWith(
      'org_1',
      'prj_checkout',
      'production-web',
      expect.any(AbortSignal)
    );
    expect(
      await screen.findByRole('list', { name: 'Ingest keys' })
    ).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'I have copied it' }));

    expect(screen.queryByTestId('one-time-key')).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(FAKE_SECRET);
  });

  it('copies the DSN from the one-time panel', async () => {
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    renderProject(
      projectClient([[]], {
        mintKey: vi.fn(() => Promise.resolve(makeMinted())),
      })
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Mint key' }));
    fireEvent.click(
      await screen.findByRole('button', { name: 'Copy Sentry DSN' })
    );

    expect(writeText).toHaveBeenCalledWith(DSN);
    expect(
      await screen.findByRole('button', { name: 'Copy Sentry DSN' })
    ).toHaveTextContent('Copied');
  });

  it('rotates a key and reveals its replacement once', async () => {
    const client = projectClient([[makeKey()]], {
      rotateKey: vi.fn(() =>
        Promise.resolve(makeMinted({ keyId: 'key_2', prefix: 'feedfb' }))
      ),
    });
    renderProject(client);

    fireEvent.click(await screen.findByRole('button', { name: 'Rotate' }));

    expect(
      within(await screen.findByTestId('one-time-key')).getByTestId(
        'secret-key'
      )
    ).toHaveTextContent(FAKE_SECRET);
    expect(client.rotateKey).toHaveBeenCalledWith(
      'org_1',
      'prj_checkout',
      'key_1',
      expect.any(AbortSignal)
    );
  });

  it('revokes a key only after confirmation, then shows it revoked', async () => {
    const client = projectClient(
      [[makeKey()], [makeKey({ revokedAt: '2026-12-22T08:00:00Z' })]],
      { revokeKey: vi.fn(() => Promise.resolve()) }
    );
    renderProject(client);

    fireEvent.click(await screen.findByRole('button', { name: 'Revoke' }));
    expect(client.revokeKey).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm revoke' }));

    expect(await screen.findByText('Revoked')).toBeVisible();
    expect(client.revokeKey).toHaveBeenCalledWith(
      'org_1',
      'prj_checkout',
      'key_1',
      expect.any(AbortSignal)
    );
    expect(
      screen.queryByRole('button', { name: 'Rotate' })
    ).not.toBeInTheDocument();
  });

  it('shows why a mint was refused', async () => {
    renderProject(
      projectClient([[]], {
        mintKey: vi.fn(() =>
          Promise.reject(
            new ApiError(403, 'Only owners and admins may mint keys.')
          )
        ),
      })
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Mint key' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Only owners and admins may mint keys.'
    );
    expect(screen.queryByTestId('one-time-key')).not.toBeInTheDocument();
  });

  it('shows an empty key list with a prompt to mint', async () => {
    renderProject(projectClient([[]]));

    expect(
      await screen.findByText(
        'No ingest keys yet. Mint one to start sending telemetry.'
      )
    ).toBeVisible();
  });
});
