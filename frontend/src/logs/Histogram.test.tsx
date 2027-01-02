import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Histogram } from './Histogram';
import { layoutHistogram } from './volume';

const START_MS = Date.parse('2026-12-26T11:00:00.000Z');
const RANGE = {
  start: new Date(START_MS).toISOString(),
  end: new Date(START_MS + 10 * 60_000).toISOString(),
};
const BARS = layoutHistogram(
  [
    { bucketStartUnixNano: START_MS * 1e6, count: 3, severity: 'ERROR' },
    { bucketStartUnixNano: START_MS * 1e6, count: 7, severity: 'INFO' },
    {
      bucketStartUnixNano: (START_MS + 5 * 60_000) * 1e6,
      count: 1,
      severity: 'WARN',
    },
  ],
  RANGE,
  '5m'
);

/**
 * Renders the chart with a brush spy and gives its plot a 200px width.
 *
 * @returns The brush spy and the plot element.
 */
function renderChart(): {
  onBrush: ReturnType<typeof vi.fn>;
  plot: HTMLElement;
} {
  const onBrush = vi.fn();
  render(<Histogram bars={BARS} total={11} range={RANGE} onBrush={onBrush} />);
  const plot = screen.getByTestId('histogram-plot');
  vi.spyOn(plot, 'getBoundingClientRect').mockReturnValue(
    new DOMRect(0, 0, 200, 40)
  );
  return { onBrush, plot };
}

describe('Histogram', () => {
  beforeEach(() => {
    Element.prototype.setPointerCapture = vi.fn();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('reads out each bucket with its severities from the keyboard', () => {
    const { plot } = renderChart();
    const readout = screen.getByTestId('histogram-readout');

    fireEvent.keyDown(plot, { key: 'ArrowRight' });
    expect(readout).toHaveTextContent(
      /^.+ to .+: 10 logs \(3 ERROR, 7 INFO\)$/
    );

    fireEvent.keyDown(plot, { key: 'End' });
    expect(readout).toHaveTextContent(/: 1 log \(1 WARN\)$/);

    fireEvent.keyDown(plot, { key: 'Escape' });
    expect(readout).toHaveTextContent('use the arrow keys');
  });

  it('reads out the bucket under the pointer', () => {
    const { plot } = renderChart();

    fireEvent.pointerMove(plot, { clientX: 150 });

    expect(screen.getByTestId('histogram-readout')).toHaveTextContent(
      ': 1 log (1 WARN)'
    );
  });

  it('narrows the range to a drag across the chart', () => {
    const { onBrush, plot } = renderChart();

    fireEvent.pointerDown(plot, { clientX: 40, pointerId: 1 });
    fireEvent.pointerMove(plot, { clientX: 120, pointerId: 1 });
    expect(screen.getByTestId('histogram-brush')).toBeInTheDocument();
    fireEvent.pointerUp(plot, { clientX: 120, pointerId: 1 });

    expect(onBrush).toHaveBeenCalledWith(
      START_MS + 2 * 60_000,
      START_MS + 6 * 60_000
    );
    expect(screen.queryByTestId('histogram-brush')).not.toBeInTheDocument();
  });

  it('narrows the range to the bucket being read on Enter', () => {
    const { onBrush, plot } = renderChart();

    fireEvent.keyDown(plot, { key: 'Enter' });
    expect(onBrush).not.toHaveBeenCalled();

    fireEvent.keyDown(plot, { key: 'ArrowRight' });
    fireEvent.keyDown(plot, { key: 'Enter' });
    expect(onBrush).toHaveBeenCalledWith(START_MS, START_MS + 5 * 60_000);
  });

  it('treats a click as a pointer, not a zoom', () => {
    const { onBrush, plot } = renderChart();

    fireEvent.pointerDown(plot, { clientX: 40, pointerId: 1 });
    fireEvent.pointerUp(plot, { clientX: 40, pointerId: 1 });

    expect(onBrush).not.toHaveBeenCalled();
  });

  it('draws no plot, axis or caption without bars', () => {
    const { container } = render(
      <Histogram bars={[]} total={0} range={RANGE} onBrush={vi.fn()} />
    );

    expect(container).toBeEmptyDOMElement();
  });

  it('reads other things than logs, without zoom or severities', () => {
    render(
      <Histogram
        bars={BARS}
        total={1}
        range={RANGE}
        noun="event"
        period="in the last 24 hours"
        bySeverity={false}
      />
    );
    const plot = screen.getByRole('group', {
      name: '1 event in the last 24 hours. Use the arrow keys to read each bucket.',
    });
    const readout = screen.getByTestId('histogram-readout');
    expect(readout).toHaveTextContent(
      /^Point at a bar or use the arrow keys to read it\.$/
    );

    fireEvent.pointerDown(plot, { clientX: 0, pointerId: 1 });
    fireEvent.pointerUp(plot, { clientX: 0, pointerId: 1 });
    fireEvent.keyDown(plot, { key: 'Home' });
    fireEvent.keyDown(plot, { key: 'Enter' });

    expect(readout).toHaveTextContent(/: 10 events$/);
    expect(screen.queryByRole('list', { name: 'Severities' })).toBeNull();
    expect(plot).not.toHaveClass('sw-histogram__plot--zoom');
  });

  it('shows a legend of the severities drawn and labels the axis', () => {
    renderChart();

    expect(screen.getByRole('list', { name: 'Severities' })).toHaveTextContent(
      'ERRORWARNINFO'
    );
    expect(screen.getByRole('group')).toHaveAccessibleName(
      '11 logs over the selected range. Use the arrow keys to read each bucket and Enter to zoom in on it.'
    );
  });
});
