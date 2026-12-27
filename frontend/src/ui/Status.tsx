/**
 * Shared loading, error and attribute displays.
 *
 * @packageDocumentation
 */

import type { Attributes } from '../api/schemas';

/** Props for {@link Loading}. */
export interface LoadingProps {
  /** What is loading, read by assistive technology. */
  readonly label: string;
}

/**
 * Shows that data is on its way.
 *
 * @param props - The label.
 * @returns A busy status element.
 */
export function Loading({ label }: LoadingProps) {
  return (
    <div
      className="sw-loading"
      role="status"
      aria-busy="true"
      aria-label={label}
    >
      <span className="sw-loading__bar" />
      <span className="sw-loading__bar" />
      <span className="sw-loading__bar" />
    </div>
  );
}

/** Props for {@link ErrorNotice}. */
export interface ErrorNoticeProps {
  /** The sentence to show. */
  readonly message: string;
}

/**
 * Shows why something failed to load.
 *
 * @param props - The message.
 * @returns An alert element.
 */
export function ErrorNotice({ message }: ErrorNoticeProps) {
  return (
    <p className="sw-error" role="alert">
      {message}
    </p>
  );
}

/** Props for {@link AttributeTable}. */
export interface AttributeTableProps {
  /** The table's caption. */
  readonly caption: string;
  /** The attributes to list. */
  readonly attributes: Attributes;
}

/**
 * Lists attributes as a key-value table, sorted by key. Renders nothing for
 * an empty map.
 *
 * @param props - The caption and attributes.
 * @returns The table, or null.
 */
export function AttributeTable({ caption, attributes }: AttributeTableProps) {
  const entries = Object.entries(attributes).sort(([left], [right]) =>
    left.localeCompare(right)
  );
  if (entries.length === 0) {
    return null;
  }
  return (
    <table className="sw-attrs">
      <caption>{caption}</caption>
      <tbody>
        {entries.map(([key, value]) => (
          <tr key={key}>
            <th scope="row">{key}</th>
            <td>{value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
