/**
 * Lays a trace's spans out as a waterfall: a depth-first tree, each row
 * placed on a shared timeline.
 *
 * @packageDocumentation
 */

import type { SpanEntry } from '../api/schemas';

/** One row of the waterfall. */
export interface WaterfallRow {
  /** The span the row draws. */
  readonly span: SpanEntry;
  /** How deep it sits in the tree; roots are 0. */
  readonly depth: number;
  /** Where its bar starts, as a percentage of the trace's duration. */
  readonly offsetPercent: number;
  /** How wide its bar is, as a percentage of the trace's duration. */
  readonly widthPercent: number;
  /** Whether its parent is missing from the trace. */
  readonly orphan: boolean;
}

/** A trace laid out as a waterfall. */
export interface WaterfallLayout {
  /** The rows in display order. */
  readonly rows: readonly WaterfallRow[];
  /** The earliest span start, in Unix nanoseconds. */
  readonly startUnixNano: number;
  /** From the earliest start to the latest end, in nanoseconds. */
  readonly durationNs: number;
  /** The distinct services, in order of first appearance. */
  readonly services: readonly string[];
}

/**
 * Orders spans by start time, then by id so ties are stable.
 *
 * @param left - One span.
 * @param right - The other span.
 * @returns A negative, zero or positive comparison.
 */
function byStart(left: SpanEntry, right: SpanEntry): number {
  return (
    left.timestampUnixNano - right.timestampUnixNano ||
    left.spanId.localeCompare(right.spanId)
  );
}

/**
 * Lays spans out as a waterfall. A span whose parent is absent becomes a root
 * marked as an orphan; spans caught in a parent cycle are appended as roots.
 *
 * @param spans - The trace's spans, in any order.
 * @returns The layout; an empty trace has no rows and zero duration.
 */
export function layoutWaterfall(spans: readonly SpanEntry[]): WaterfallLayout {
  if (spans.length === 0) {
    return { rows: [], startUnixNano: 0, durationNs: 0, services: [] };
  }
  const ids = new Set(spans.map((span) => span.spanId));
  const children = new Map<string, SpanEntry[]>();
  const roots: SpanEntry[] = [];
  for (const span of spans) {
    const parent = span.parentSpanId;
    if (parent === '' || parent === span.spanId || !ids.has(parent)) {
      roots.push(span);
    } else {
      const siblings = children.get(parent) ?? [];
      siblings.push(span);
      children.set(parent, siblings);
    }
  }
  for (const siblings of children.values()) {
    siblings.sort(byStart);
  }
  roots.sort(byStart);

  const start = Math.min(...spans.map((span) => span.timestampUnixNano));
  const end = Math.max(
    ...spans.map((span) => span.timestampUnixNano + span.durationNs)
  );
  const durationNs = Math.max(end - start, 0);
  const scale = durationNs > 0 ? 100 / durationNs : 0;

  const rows: WaterfallRow[] = [];
  const visited = new Set<SpanEntry>();

  /**
   * Appends a subtree to the rows, depth first.
   *
   * @param root - The subtree's root.
   * @param orphan - Whether the root's parent is missing.
   */
  function visit(root: SpanEntry, orphan: boolean): void {
    const stack: { span: SpanEntry; depth: number }[] = [
      { span: root, depth: 0 },
    ];
    while (stack.length > 0) {
      const next = stack.pop();
      if (next === undefined || visited.has(next.span)) {
        continue;
      }
      visited.add(next.span);
      const { span, depth } = next;
      rows.push({
        span,
        depth,
        offsetPercent: (span.timestampUnixNano - start) * scale,
        widthPercent: span.durationNs * scale,
        orphan: orphan && span === root && span.parentSpanId !== '',
      });
      const kids = children.get(span.spanId) ?? [];
      for (let index = kids.length - 1; index >= 0; index -= 1) {
        const kid = kids[index];
        if (kid !== undefined) {
          stack.push({ span: kid, depth: depth + 1 });
        }
      }
    }
  }

  for (const root of roots) {
    visit(root, true);
  }
  for (const span of [...spans].sort(byStart)) {
    if (!visited.has(span)) {
      visit(span, false);
    }
  }

  const services = [...new Set(rows.map((row) => row.span.service))];
  return { rows, startUnixNano: start, durationNs, services };
}
