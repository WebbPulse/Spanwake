/**
 * The console's account screens' paths, and the notices a redirect carries to
 * the sign-in page.
 *
 * @packageDocumentation
 */

/** The sign-in page. */
export const SIGN_IN_PATH = '/login';

/** The sign-up page. */
export const SIGN_UP_PATH = '/register';

/** The page that requests a password reset link. */
export const FORGOT_PASSWORD_PATH = '/forgot-password';

/** The page a user who already has an org creates another one on. */
export const CREATE_ORG_PATH = '/orgs/new';

/** The page a user with no org is sent to. */
export const CREATE_FIRST_ORG_PATH = '/orgs/first';

/** The query parameter naming the notice the sign-in page shows. */
const NOTICE_PARAM = 'notice';

/** The notices the sign-in page can show, by their parameter value. */
const NOTICES = {
  verified: 'Your email address is verified. Sign in to continue.',
  reset: 'Your password is changed. Sign in with the new one.',
} as const;

/** The name of a sign-in notice. */
export type SignInNotice = keyof typeof NOTICES;

/**
 * Builds the sign-in URL that shows a notice.
 *
 * @param notice - The notice.
 * @returns The path and query string.
 */
export function signInWithNotice(notice: SignInNotice): string {
  return `${SIGN_IN_PATH}?${NOTICE_PARAM}=${notice}`;
}

/**
 * Reads the notice a sign-in URL asks for.
 *
 * @param params - The URL's query parameters.
 * @returns The sentence to show, or null for a missing or unknown notice.
 */
export function readSignInNotice(params: URLSearchParams): string | null {
  const name = params.get(NOTICE_PARAM);
  return name === 'verified' || name === 'reset' ? NOTICES[name] : null;
}
