/**
 * The product mark, in one place so a rebrand changes one file.
 *
 * @packageDocumentation
 */

import markUrl from '../assets/brand/mark.svg';

/**
 * Shows the mark and the product name as the page's top-level heading.
 *
 * @returns The heading.
 */
export function Logo() {
  return (
    <h1 className="sw-brand">
      <img className="sw-brand__mark" src={markUrl} alt="" />
      Spanwake
    </h1>
  );
}
