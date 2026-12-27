import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ConsoleRoute } from '../navigation/route';
import { FacetPicker } from './FacetPicker';
import type { FacetOptions } from './facets';
import { MAX_FILTER_VALUES } from './filters';

const LISTED: FacetOptions = {
  status: 'ready',
  values: ['api', 'api-gateway', 'checkout'],
  more: false,
};

/**
 * Renders a services picker.
 *
 * @param options - The values to offer.
 * @param selected - The values picked.
 * @param orgId - The open org, or null.
 * @returns The change and navigation spies.
 */
function renderPicker(
  options: FacetOptions,
  selected: readonly string[] = [],
  orgId: string | null = 'org_1'
) {
  const onChange = vi.fn<(selected: readonly string[]) => void>();
  const navigate = vi.fn<(route: ConsoleRoute) => void>();
  render(
    <FacetPicker
      label="Services"
      noun="service"
      options={options}
      orgId={orgId}
      navigate={navigate}
      selected={selected}
      onChange={onChange}
    />
  );
  return { onChange, navigate };
}

/**
 * Finds the button that opens the picker.
 *
 * @returns The button.
 */
function trigger(): HTMLElement {
  return screen.getByRole('button', { name: 'Add service' });
}

/**
 * Opens the picker.
 *
 * @returns Its search field.
 */
function openPicker(): HTMLElement {
  fireEvent.click(trigger());
  return screen.getByRole('combobox', { name: 'Search services' });
}

/**
 * Reads the values on offer.
 *
 * @returns Each option's text.
 */
function offered(): readonly (string | null)[] {
  return screen.queryAllByRole('option').map((option) => option.textContent);
}

describe('FacetPicker', () => {
  it('filters as you type and picks with the keyboard', () => {
    const { onChange } = renderPicker(LISTED, ['checkout']);
    const search = openPicker();
    expect(offered()).toEqual(['api', 'api-gateway', 'checkout']);

    fireEvent.change(search, { target: { value: 'API' } });
    expect(offered()).toEqual(['api', 'api-gateway']);

    fireEvent.keyDown(search, { key: 'ArrowDown' });
    fireEvent.keyDown(search, { key: 'Enter' });
    expect(onChange).toHaveBeenCalledWith(['checkout', 'api-gateway']);
  });

  it('says so when nothing matches the typed text', () => {
    renderPicker(LISTED);
    fireEvent.change(openPicker(), { target: { value: 'zzz' } });
    expect(offered()).toEqual([]);
    expect(screen.getByText('No service matches.')).toBeInTheDocument();
  });

  it('is disabled and says so while values load', () => {
    renderPicker({ status: 'loading' });
    expect(trigger()).toBeDisabled();
    expect(trigger()).toHaveAccessibleDescription('Loading services…');
  });

  it('is disabled and says why when the values cannot be read', () => {
    renderPicker({ status: 'error', message: 'The catalog is unavailable.' });
    expect(trigger()).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'The service list could not be loaded: The catalog is unavailable.'
    );
  });

  it('points an org with no telemetry at its projects', () => {
    const { navigate } = renderPicker({
      status: 'ready',
      values: [],
      more: false,
    });
    expect(trigger()).toBeDisabled();
    expect(
      screen.getByText(/No services have sent telemetry yet\./)
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('link', { name: 'Set up a project' }));
    expect(navigate).toHaveBeenCalledWith({
      view: 'projects',
      orgId: 'org_1',
      projectId: null,
    });
  });

  it('asks for an org when none is open', () => {
    const { navigate } = renderPicker({ status: 'no-org' }, [], null);
    expect(trigger()).toBeDisabled();
    fireEvent.click(screen.getByRole('link', { name: 'Open an org' }));
    expect(navigate).toHaveBeenCalledWith({
      view: 'projects',
      orgId: null,
      projectId: null,
    });
  });

  it('says when only part of the list is on offer', () => {
    renderPicker({ status: 'ready', values: ['api'], more: true }, ['ghost']);
    expect(
      screen.getByText('Only the first 1 services are listed.')
    ).toBeInTheDocument();
    expect(screen.queryByText('not seen')).not.toBeInTheDocument();
  });

  it('marks a picked value the catalog does not hold, and removes it', () => {
    const { onChange } = renderPicker(LISTED, ['api', 'chekout']);
    expect(
      screen.getByRole('button', { name: 'Remove service api' })
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole('button', {
        name: 'Remove service chekout, not seen in this org',
      })
    );
    expect(onChange).toHaveBeenCalledWith(['api']);
  });

  it('offers no further values once the filter is full', () => {
    const selected = Array.from(
      { length: MAX_FILTER_VALUES },
      (_, index) => `svc-${String(index)}`
    );
    const { onChange } = renderPicker(LISTED, selected);
    openPicker();
    fireEvent.click(screen.getByRole('option', { name: 'api' }));
    expect(onChange).not.toHaveBeenCalled();
  });
});
