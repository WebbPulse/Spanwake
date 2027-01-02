/**
 * An event's stack trace. Every text in it comes from the tenant and is shown
 * as text only.
 *
 * @packageDocumentation
 */

import { framePlace, frameRuns } from './frames';
import { countOf } from './labels';
import type { ErrorEvent, StackFrame } from './schemas';

/** Props for {@link StackTrace}. */
export interface StackTraceProps {
  /** The event. */
  readonly event: ErrorEvent;
}

/**
 * Shows an event's stack, innermost call first, with the tenant's own frames
 * open and each run of library frames folded. The first run opens when no
 * frame is the tenant's. The runtime's own text follows, folded unless no
 * frames were parsed from it.
 *
 * @param props - The event.
 * @returns The stack trace, or a sentence saying there is none.
 */
export function StackTrace({ event }: StackTraceProps) {
  const runs = frameRuns(event.frames);
  const anyInApp = runs.some((run) => run.inApp);
  if (runs.length === 0 && event.stacktrace === '') {
    return <p className="sw-muted">This event has no stack trace.</p>;
  }
  return (
    <>
      {runs.length > 0 && (
        <ol className="sw-frames" aria-label="Stack frames">
          {runs.flatMap((run) =>
            run.inApp
              ? run.frames.map((frame, index) => (
                  <Frame key={run.start + index} frame={frame} />
                ))
              : [
                  <li key={run.start}>
                    <details className="sw-disclosure" open={!anyInApp}>
                      <summary>
                        {countOf(run.frames.length, 'library frame')}
                      </summary>
                      <ol>
                        {run.frames.map((frame, index) => (
                          <Frame key={run.start + index} frame={frame} />
                        ))}
                      </ol>
                    </details>
                  </li>,
                ]
          )}
        </ol>
      )}
      {event.stacktrace !== '' && (
        <details className="sw-disclosure" open={runs.length === 0}>
          <summary>Raw stack trace</summary>
          <pre>{event.stacktrace}</pre>
        </details>
      )}
    </>
  );
}

/** Props for {@link Frame}. */
interface FrameProps {
  /** The frame. */
  readonly frame: StackFrame;
}

/**
 * Shows one call: its function and where its code is.
 *
 * @param props - The frame.
 * @returns The list item.
 */
function Frame({ frame }: FrameProps) {
  return (
    <li
      className={frame.inApp ? 'sw-frame sw-frame--app' : 'sw-frame'}
      data-testid={frame.inApp ? 'frame-app' : 'frame-library'}
    >
      <p className="sw-frame__function">
        {frame.function === '' ? 'Unknown function' : frame.function}
      </p>
      <p className="sw-frame__place">{framePlace(frame)}</p>
    </li>
  );
}
