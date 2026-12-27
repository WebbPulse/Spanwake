import { describe, expect, it } from 'vitest';
import { BASE_NANO, makeSpan } from '../test/fixtures';
import { layoutWaterfall } from './waterfall';

describe('layoutWaterfall', () => {
  it('orders spans depth first by start time and places them on the timeline', () => {
    const root = makeSpan({ spanId: 'r', name: 'root', durationNs: 100 });
    const late = makeSpan({
      spanId: 'b',
      parentSpanId: 'r',
      name: 'late',
      timestampUnixNano: BASE_NANO + 60,
      durationNs: 40,
    });
    const early = makeSpan({
      spanId: 'a',
      parentSpanId: 'r',
      name: 'early',
      timestampUnixNano: BASE_NANO + 10,
      durationNs: 20,
    });
    const grandchild = makeSpan({
      spanId: 'c',
      parentSpanId: 'a',
      name: 'db',
      timestampUnixNano: BASE_NANO + 15,
      durationNs: 5,
      service: 'db',
    });

    const layout = layoutWaterfall([late, grandchild, root, early]);

    expect(
      layout.rows.map((row) => [
        row.span.name,
        row.depth,
        row.offsetPercent,
        row.widthPercent,
      ])
    ).toEqual([
      ['root', 0, 0, 100],
      ['early', 1, 10, 20],
      ['db', 2, 15, 5],
      ['late', 1, 60, 40],
    ]);
    expect(layout.durationNs).toBe(100);
    expect(layout.services).toEqual(['checkout', 'db']);
  });

  it('treats a span with a missing parent as an orphan root', () => {
    const layout = layoutWaterfall([
      makeSpan({ spanId: 'r', durationNs: 10 }),
      makeSpan({
        spanId: 'o',
        parentSpanId: 'gone',
        timestampUnixNano: BASE_NANO + 5,
        durationNs: 10,
      }),
    ]);

    expect(
      layout.rows.map((row) => [row.span.spanId, row.depth, row.orphan])
    ).toEqual([
      ['r', 0, false],
      ['o', 0, true],
    ]);
    expect(layout.durationNs).toBe(15);
  });

  it('keeps every span of a parent cycle exactly once', () => {
    const layout = layoutWaterfall([
      makeSpan({ spanId: 'x', parentSpanId: 'y' }),
      makeSpan({
        spanId: 'y',
        parentSpanId: 'x',
        timestampUnixNano: BASE_NANO + 1,
      }),
    ]);

    expect(layout.rows.map((row) => row.span.spanId)).toEqual(['x', 'y']);
  });

  it('lays out an empty trace and a zero-length one', () => {
    expect(layoutWaterfall([]).rows).toEqual([]);
    expect(
      layoutWaterfall([makeSpan({ durationNs: 0 })]).rows[0]
    ).toMatchObject({ offsetPercent: 0, widthPercent: 0 });
  });
});
