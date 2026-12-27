import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { LogFacets } from './facets';
import { DEFAULT_LOG_SEARCH, type LogSearchState } from './filters';
import { SearchForm } from './SearchForm';

const LISTED: LogFacets = {
  services: { status: 'ready', values: ['api', 'checkout'], more: false },
  environments: { status: 'ready', values: ['production'], more: false },
};

const NO_ORG: LogFacets = {
  services: { status: 'no-org' },
  environments: { status: 'no-org' },
};

/**
 * Renders the form and returns its submit spy.
 *
 * @param facets - The facet values to offer.
 * @param initial - The search the form starts from.
 * @returns The spy the form calls on submit.
 */
function renderForm(
  facets: LogFacets,
  initial: LogSearchState = DEFAULT_LOG_SEARCH
) {
  const onSearch = vi.fn<(search: LogSearchState) => void>();
  render(
    <SearchForm
      initial={initial}
      facets={facets}
      navigate={vi.fn()}
      onSearch={onSearch}
    />
  );
  return onSearch;
}

describe('SearchForm', () => {
  it('folds the filters behind a Filters button that counts the ones in use', () => {
    renderForm(NO_ORG, {
      ...DEFAULT_LOG_SEARCH,
      severities: ['ERROR'],
      services: ['api'],
    });
    const toggle = screen.getByRole('button', { name: 'Filters (2)' });
    const filters = screen.getByTestId('search-filters');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveAttribute('aria-controls', filters.id);
    expect(filters).not.toHaveClass('sw-search__filters--open');

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(filters).toHaveClass('sw-search__filters--open');

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
  });

  it('shows severities as chips that toggle a checkbox', () => {
    const onSearch = renderForm(NO_ORG);
    const warn = screen.getByRole('checkbox', { name: 'WARN' });
    expect(warn.closest('label')).toHaveClass('sw-chip');
    fireEvent.click(warn);
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ severities: ['WARN'] })
    );
  });

  it('keeps values from the link removable when the list is unavailable', () => {
    const onSearch = renderForm(NO_ORG, {
      ...DEFAULT_LOG_SEARCH,
      services: ['api', 'checkout'],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Remove service api' }));
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ services: ['checkout'] })
    );
  });

  it('searches several services and an environment from the listed values', () => {
    const onSearch = renderForm(LISTED, {
      ...DEFAULT_LOG_SEARCH,
      orgId: 'org_1',
    });
    fireEvent.click(screen.getByRole('button', { name: 'Add service' }));
    fireEvent.click(screen.getByRole('option', { name: 'api' }));
    fireEvent.click(screen.getByRole('option', { name: 'checkout' }));
    fireEvent.keyDown(
      screen.getByRole('combobox', { name: 'Search services' }),
      { key: 'Escape' }
    );
    fireEvent.click(screen.getByRole('button', { name: 'Add environment' }));
    fireEvent.click(screen.getByRole('option', { name: 'production' }));
    fireEvent.keyDown(
      screen.getByRole('combobox', { name: 'Search environments' }),
      { key: 'Escape' }
    );
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenCalledWith({
      ...DEFAULT_LOG_SEARCH,
      orgId: 'org_1',
      services: ['api', 'checkout'],
      environments: ['production'],
    });
  });

  it('keeps a range dragged on the chart until another range is picked', () => {
    const dragged: LogSearchState = {
      ...DEFAULT_LOG_SEARCH,
      since: '2026-12-26T10:00:00.000Z',
      until: '2026-12-26T10:30:00.000Z',
    };
    const onSearch = renderForm(NO_ORG, dragged);
    const range = screen.getByRole('combobox', { name: 'Range' });

    expect(range).toHaveDisplayValue('Selected range');
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenLastCalledWith(dragged);

    fireEvent.change(range, { target: { value: '6h' } });
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenLastCalledWith({
      ...dragged,
      range: '6h',
      since: null,
      until: null,
    });
  });
});
