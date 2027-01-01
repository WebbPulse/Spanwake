import { render, renderHook, screen } from '@testing-library/react';
import { useInfiniteList } from '@webbpulse/api-client/react';
import { describe, expect, it, vi } from 'vitest';
import { accepted, makeClient } from '../test/fixtures';
import {
  queryPages,
  useListOptions,
  type ListPage,
  type ReadListPage,
} from './lists';

/** Props for {@link Names}. */
interface NamesProps {
  /** Reads a page of names. */
  readonly readPage: ReadListPage<string>;
}

/**
 * Lists names under one fixed key.
 *
 * @param props - The page reader.
 * @returns The names, or a wait.
 */
function Names({ readPage }: NamesProps) {
  const list = useInfiniteList(useListOptions(['names'], readPage));
  return <p>{list.items === null ? 'waiting' : list.items.join(' ')}</p>;
}

describe('useListOptions', () => {
  it('reads on through empty pages to the next rows', async () => {
    const pages: Readonly<Record<string, ListPage<string>>> = {
      first: { items: [], nextCursor: 'second' },
      second: { items: [], nextCursor: 'third' },
      third: { items: ['ada'], nextCursor: null },
    };
    const readPage = vi.fn((cursor: string | null) =>
      Promise.resolve(
        pages[cursor ?? 'first'] ?? { items: [], nextCursor: null }
      )
    );
    const { result } = renderHook(() => useListOptions(['names'], readPage));

    const page = await result.current.fetchPage(undefined, {
      signal: new AbortController().signal,
    });

    expect(page).toEqual({
      items: ['ada'],
      next_cursor: null,
      total: null,
      total_is_lower_bound: false,
    });
    expect(readPage).toHaveBeenCalledTimes(3);
  });

  it('never draws rows an earlier mount read', async () => {
    const first = render(
      <Names
        readPage={() =>
          Promise.resolve({ items: ['theirs'], nextCursor: null })
        }
      />
    );
    expect(await screen.findByText('theirs')).toBeVisible();
    first.unmount();

    render(
      <Names
        readPage={() => Promise.resolve({ items: ['mine'], nextCursor: null })}
      />
    );

    expect(screen.queryByText('theirs')).not.toBeInTheDocument();
    expect(screen.getByText('waiting')).toBeVisible();
    expect(await screen.findByText('mine')).toBeVisible();
  });
});

describe('queryPages', () => {
  it('runs the query once and reads each page from it', async () => {
    const start = vi.fn(() => Promise.resolve(accepted('q1')));
    const readResults = vi.fn((_queryId: string, token: string | null) =>
      Promise.resolve({
        items: [token ?? 'start'],
        nextPageToken: token === null ? 'p2' : null,
      })
    );
    const read = queryPages(makeClient(), start, readResults);
    const { signal } = new AbortController();

    const first = await read(null, signal);
    const second = await read(first.nextCursor, signal);

    expect([...first.items, ...second.items]).toEqual(['start', 'p2']);
    expect(second.nextCursor).toBeNull();
    expect(start).toHaveBeenCalledTimes(1);
    expect(readResults).toHaveBeenLastCalledWith('q1', 'p2', 100, signal);
  });
});
