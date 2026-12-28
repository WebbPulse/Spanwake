/**
 * The error groups read so far, their selection and the bulk actions on it.
 *
 * @packageDocumentation
 */

import { formatCount as formatListCount } from '@webbpulse/api-client';
import { useListEndTrigger } from '@webbpulse/api-client/react';
import { useEffect, useRef, useState } from 'react';
import { RouteLink } from '../navigation/RouteLink';
import type { ConsoleRoute } from '../navigation/route';
import { useAction } from '../projects/useAction';
import { moveRowFocus } from '../ui/keyboard';
import { RequestError } from '../ui/RequestError';
import { ErrorNotice } from '../ui/Status';
import { Timestamp } from '../ui/Timestamp';
import { changeStates, type BulkResult } from './bulk';
import { useErrorGroupsClient } from './context';
import { countErrorFilters, type ErrorSearchState } from './filters';
import { countOf, STATE_LABELS, toUnixNano } from './labels';
import type { ErrorGroup, ErrorState } from './schemas';
import { Sparkline } from './Sparkline';
import type { LoadedGroups } from './useErrorGroups';

/** The states a selection can be moved to, and the button for each. */
const BULK_ACTIONS: readonly {
  readonly state: ErrorState;
  readonly label: string;
}[] = [
  { state: 'resolved', label: 'Resolve' },
  { state: 'ignored', label: 'Ignore' },
];

/** Props for {@link ErrorResults}. */
export interface ErrorResultsProps {
  /** The groups read so far. */
  readonly loaded: LoadedGroups;
  /** The search they match. */
  readonly search: ErrorSearchState;
  /** The org they belong to. */
  readonly orgId: string;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** Reads the next page. */
  readonly loadMore: () => void;
  /** Takes in groups whose state changed. */
  readonly onChanged: (changed: readonly ErrorGroup[]) => void;
}

/**
 * Lists the groups read so far and reads the next page as the end of the list
 * comes into view. The selection holds as pages arrive. A bulk change sends
 * one request per selected group; the ones that fail stay selected and are
 * named with the reason.
 *
 * @param props - The groups, their search and org, the navigator, the page
 *   loader and the change handler.
 * @returns The count, the bulk actions and the list.
 */
export function ErrorResults({
  loaded,
  search,
  orgId,
  navigate,
  loadMore,
  onChanged,
}: ErrorResultsProps) {
  const client = useErrorGroupsClient();
  const { groups, total, totalIsLowerBound, hasMore, loadingMore, moreError } =
    loaded;
  const [selected, setSelected] = useState<ReadonlySet<string>>(
    () => new Set()
  );
  const [result, setResult] = useState<BulkResult | null>(null);
  const { pending, run } = useAction();
  const canLoadMore = hasMore && moreError === null;
  const end = useListEndTrigger({
    hasMore: canLoadMore,
    loading: loadingMore,
    onLoadMore: loadMore,
  });
  const chosen = groups.filter((group) => selected.has(group.groupId));

  /**
   * Moves every selected group to a state.
   *
   * @param state - The state.
   */
  function change(state: ErrorState): void {
    setResult(null);
    run(async (signal) => {
      const outcome = await changeStates(client, orgId, chosen, state, signal);
      if (signal.aborted) {
        return;
      }
      onChanged(outcome.updated);
      setSelected((current) => {
        const next = new Set(current);
        for (const group of outcome.updated) {
          next.delete(group.groupId);
        }
        return next;
      });
      setResult(outcome);
    });
  }

  return (
    <>
      {result !== null && <BulkOutcome result={result} />}
      {groups.length === 0 && !hasMore ? (
        <NoErrors search={search} />
      ) : (
        <>
          <p className="sw-total" data-testid="error-total">
            <strong>
              {formatListCount({
                total,
                totalIsLowerBound,
                loadedCount: groups.length,
                hasMore,
              })}
            </strong>{' '}
            matching {total === 1 && !totalIsLowerBound ? 'error' : 'errors'}
          </p>
          <div className="sw-bulk" role="group" aria-label="Bulk actions">
            <SelectAll
              count={groups.length}
              chosen={chosen.length}
              disabled={pending}
              onChange={(all) => {
                setSelected(
                  new Set(all ? groups.map((group) => group.groupId) : [])
                );
              }}
            />
            <span className="sw-muted" data-testid="error-selected">
              {countOf(chosen.length, 'error')} selected
            </span>
            {BULK_ACTIONS.map(({ state, label }) => (
              <button
                key={state}
                type="button"
                className="sw-button sw-button--plain sw-button--small"
                disabled={pending || chosen.length === 0}
                onClick={() => {
                  change(state);
                }}
              >
                {label}
              </button>
            ))}
            {pending && <span role="status">Updating…</span>}
          </div>
          <ol
            className="sw-logs"
            aria-label="Error groups"
            onKeyDown={(event) => {
              if (event.target instanceof HTMLInputElement) {
                moveRowFocus(event);
              }
            }}
          >
            {groups.map((group) => (
              <ErrorRow
                key={group.groupId}
                group={group}
                orgId={orgId}
                search={search}
                navigate={navigate}
                selected={selected.has(group.groupId)}
                disabled={pending}
                onSelect={(on) => {
                  setSelected((current) => {
                    const next = new Set(current);
                    if (on) {
                      next.add(group.groupId);
                    } else {
                      next.delete(group.groupId);
                    }
                    return next;
                  });
                }}
              />
            ))}
          </ol>
        </>
      )}
      {moreError !== null && (
        <RequestError failure={moreError} onRetry={loadMore} />
      )}
      {canLoadMore && (
        <button
          ref={end.ref}
          type="button"
          className="sw-button sw-button--quiet"
          disabled={loadingMore}
          aria-busy={loadingMore}
          onClick={loadMore}
        >
          {loadingMore ? 'Loading more…' : 'Load more'}
        </button>
      )}
    </>
  );
}

/** Props for {@link NoErrors}. */
interface NoErrorsProps {
  /** The search that matched nothing. */
  readonly search: ErrorSearchState;
}

/**
 * Says that nothing matches a search, and which status was searched.
 *
 * @param props - The search.
 * @returns The empty state.
 */
function NoErrors({ search }: NoErrorsProps) {
  const filtered = countErrorFilters({ ...search, state: 'unresolved' }) > 0;
  const status =
    search.state === null ? '' : `${STATE_LABELS[search.state].toLowerCase()} `;
  return (
    <div className="sw-scene">
      <p className="sw-scene__message">
        No {status}errors{filtered ? ' match these filters' : ''}.
      </p>
    </div>
  );
}

/** Props for {@link SelectAll}. */
interface SelectAllProps {
  /** How many groups are listed. */
  readonly count: number;
  /** How many of them are selected. */
  readonly chosen: number;
  /** Whether the selection is locked. */
  readonly disabled: boolean;
  /** Selects every listed group, or none. */
  readonly onChange: (all: boolean) => void;
}

/**
 * A checkbox that selects every listed group and shows a partial selection.
 *
 * @param props - The counts, the lock and the change handler.
 * @returns The labelled checkbox.
 */
function SelectAll({ count, chosen, disabled, onChange }: SelectAllProps) {
  return (
    <label className="sw-bulk__all">
      <input
        ref={(input) => {
          if (input !== null) {
            input.indeterminate = chosen > 0 && chosen < count;
          }
        }}
        type="checkbox"
        className="sw-check"
        checked={count > 0 && chosen === count}
        disabled={disabled || count === 0}
        onChange={(event) => {
          onChange(event.target.checked);
        }}
      />
      Select all listed
    </label>
  );
}

/** Props for {@link BulkOutcome}. */
interface BulkOutcomeProps {
  /** What the bulk change did. */
  readonly result: BulkResult;
}

/**
 * Says what a bulk change did, names every group it could not change, and
 * takes focus because the buttons that started it are disabled by then.
 *
 * @param props - The result.
 * @returns The message.
 */
function BulkOutcome({ result }: BulkOutcomeProps) {
  const { state, updated, failures } = result;
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    ref.current?.focus();
  }, [result]);
  const asked = updated.length + failures.length;
  return (
    <div
      ref={ref}
      tabIndex={-1}
      className="sw-bulk__outcome"
      data-testid="bulk-outcome"
    >
      {updated.length > 0 && (
        <p role="status">
          {STATE_LABELS[state]} {countOf(updated.length, 'error')}.
        </p>
      )}
      {failures.length > 0 && (
        <>
          <ErrorNotice
            message={`${String(failures.length)} of ${countOf(asked, 'error')} could not be updated and stayed selected.`}
          />
          <ul aria-label="Errors not updated">
            {failures.map(({ group, message }) => (
              <li key={group.groupId}>
                {group.title}: {message}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

/** Props for {@link ErrorRow}. */
interface ErrorRowProps {
  /** The group. */
  readonly group: ErrorGroup;
  /** The org it belongs to. */
  readonly orgId: string;
  /** The search it matched, which its page links back to. */
  readonly search: ErrorSearchState;
  /** Pushes a new route. */
  readonly navigate: (route: ConsoleRoute) => void;
  /** Whether it is selected. */
  readonly selected: boolean;
  /** Whether the selection is locked. */
  readonly disabled: boolean;
  /** Selects or deselects it. */
  readonly onSelect: (on: boolean) => void;
}

/**
 * Shows one group's title, culprit, services, environments, counts and times
 * beside its checkbox, and names its state when the list mixes states.
 *
 * @param props - The group, its org and search, the navigator, its selection
 *   and the select handler.
 * @returns The list item.
 */
function ErrorRow({
  group,
  orgId,
  search,
  navigate,
  selected,
  disabled,
  onSelect,
}: ErrorRowProps) {
  return (
    <li
      className={`sw-log sw-group${selected ? ' sw-group--selected' : ''}`}
      data-testid="error-row"
    >
      <input
        type="checkbox"
        className="sw-check"
        data-nav-row=""
        aria-label={`Select ${group.title}`}
        checked={selected}
        disabled={disabled}
        onChange={(event) => {
          onSelect(event.target.checked);
        }}
      />
      <div className="sw-group__what">
        <p className="sw-group__title">
          <RouteLink
            navigate={navigate}
            to={{ view: 'error', groupId: group.groupId, from: search }}
          >
            {group.title}
          </RouteLink>
        </p>
        {group.culprit !== '' && (
          <p className="sw-group__culprit">{group.culprit}</p>
        )}
        <p className="sw-group__tags">
          {search.state === null && (
            <span className="sw-tag">{STATE_LABELS[group.state]}</span>
          )}{' '}
          {group.services.map((service) => (
            <span key={`service:${service}`} className="sw-tag sw-tag--service">
              {service}
            </span>
          ))}{' '}
          {group.environments.map((environment) => (
            <span key={`environment:${environment}`} className="sw-tag">
              {environment}
            </span>
          ))}
        </p>
      </div>
      <Sparkline orgId={orgId} groupId={group.groupId} />
      <p className="sw-group__count">{countOf(group.eventCount, 'event')}</p>
      <dl className="sw-group__seen">
        <div>
          <dt>Last seen</dt>
          <dd>
            <Timestamp unixNano={toUnixNano(group.lastSeen)} />
          </dd>
        </div>
        <div>
          <dt>First seen</dt>
          <dd>
            <Timestamp unixNano={toUnixNano(group.firstSeen)} />
          </dd>
        </div>
      </dl>
    </li>
  );
}
