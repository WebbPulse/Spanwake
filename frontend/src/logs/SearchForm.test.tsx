import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { UNLISTED_FACETS, type LogFacets } from './facets';
import { DEFAULT_LOG_SEARCH, type LogSearchState } from './filters';
import { SearchForm } from './SearchForm';

const LISTED: LogFacets = {
  services: ['api', 'checkout'],
  environments: ['production'],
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
  render(<SearchForm initial={initial} facets={facets} onSearch={onSearch} />);
  return onSearch;
}

describe('SearchForm', () => {
  it('folds the filters behind a Filters button that counts the ones in use', () => {
    renderForm(UNLISTED_FACETS, {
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
    const onSearch = renderForm(UNLISTED_FACETS);
    const warn = screen.getByRole('checkbox', { name: 'WARN' });
    expect(warn.closest('label')).toHaveClass('sw-chip');
    fireEvent.click(warn);
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ severities: ['WARN'] })
    );
  });

  it('disables the pickers and says why while the API cannot list values', () => {
    renderForm(UNLISTED_FACETS);
    expect(
      screen.getByRole('combobox', { name: 'Add service' })
    ).toBeDisabled();
    expect(
      screen.getByRole('combobox', { name: 'Add environment' })
    ).toBeDisabled();
    expect(
      screen.getByText('The service list is not available yet.')
    ).toBeInTheDocument();
  });

  it('keeps values from the link removable when the list is unavailable', () => {
    const onSearch = renderForm(UNLISTED_FACETS, {
      ...DEFAULT_LOG_SEARCH,
      services: ['api', 'checkout'],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Remove service api' }));
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ services: ['checkout'] })
    );
  });

  it('offers only listed values that are not picked yet', () => {
    const onSearch = renderForm(LISTED);
    const picker = screen.getByRole('combobox', { name: 'Add service' });
    fireEvent.change(picker, { target: { value: 'checkout' } });
    expect(
      screen.getByRole('button', { name: 'Remove service checkout' })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('option', { name: 'checkout' })
    ).not.toBeInTheDocument();
    fireEvent.change(
      screen.getByRole('combobox', { name: 'Add environment' }),
      {
        target: { value: 'production' },
      }
    );
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({
        services: ['checkout'],
        environments: ['production'],
      })
    );
  });

  it('says when no values have been seen', () => {
    renderForm({ services: [], environments: [] });
    expect(
      screen.getByText('No services have sent telemetry yet.')
    ).toBeInTheDocument();
  });

  it('keeps a range dragged on the chart until another range is picked', () => {
    const dragged: LogSearchState = {
      ...DEFAULT_LOG_SEARCH,
      since: '2026-12-26T10:00:00.000Z',
      until: '2026-12-26T10:30:00.000Z',
    };
    const onSearch = renderForm(UNLISTED_FACETS, dragged);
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
