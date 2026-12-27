/**
 * The page that creates an org.
 *
 * @packageDocumentation
 */

import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  AccountField,
  AccountForm,
  AccountScreen,
  SignOutButton,
} from '../account/AccountScreen';
import { routeHref } from '../navigation/route';
import { useAction } from '../projects/useAction';
import type { CreateOrg } from './client';
import { isSlug, slugFromName } from './slug';

/** Shown for a slug the API would refuse. */
export const SLUG_RULES =
  'A short name is 3 to 40 lowercase letters, digits and hyphens, and starts and ends with a letter or digit.';

/** Props for {@link CreateOrgPage}. */
export interface CreateOrgPageProps {
  /** Creates the org. */
  readonly createOrg: CreateOrg;
  /** Whether the user has no org yet, so there is nothing to go back to. */
  readonly first: boolean;
}

/**
 * Creates an org and opens its projects. The short name follows the name until
 * the user edits it.
 *
 * @param props - The create call and whether this is the user's first org.
 * @returns The page.
 */
export function CreateOrgPage({ createOrg, first }: CreateOrgPageProps) {
  const navigate = useNavigate();
  const create = useAction();
  const [name, setName] = useState('');
  const [editedSlug, setEditedSlug] = useState<string | null>(null);
  const [malformed, setMalformed] = useState(false);
  const slug = editedSlug ?? slugFromName(name);

  /** Creates the entered org. */
  function onSubmit(): void {
    const body = { name: name.trim(), slug: slug.trim() };
    const valid = body.name !== '' && isSlug(body.slug);
    setMalformed(!valid);
    if (!valid) {
      return;
    }
    create.run(async (signal) => {
      const org = await createOrg(body, signal);
      await navigate(
        `/${routeHref({ view: 'projects', orgId: org.orgId, projectId: null })}`,
        { replace: true }
      );
    });
  }

  return (
    <AccountScreen
      title={first ? 'Create your first org' : 'Create an org'}
      actions={<SignOutButton />}
    >
      <p className="sw-muted">
        An org holds your projects, their ingest keys and their telemetry.
      </p>
      <AccountForm
        label="Create an org"
        action="Create org"
        submission={{
          pending: create.pending,
          problem: malformed ? SLUG_RULES : create.error,
        }}
        onSubmit={onSubmit}
      >
        <AccountField
          label="Name"
          name="name"
          type="text"
          autoComplete="organization"
          value={name}
          onChange={setName}
        />
        <AccountField
          label="Short name"
          name="slug"
          type="text"
          autoComplete="off"
          value={slug}
          onChange={setEditedSlug}
        />
      </AccountForm>
      {!first && (
        <p>
          <Link to="/">Back to the console</Link>
        </p>
      )}
    </AccountScreen>
  );
}
