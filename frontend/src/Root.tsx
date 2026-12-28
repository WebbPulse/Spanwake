import type { ApiClient } from '@webbpulse/api-client';
import { RESET_PASSWORD_PATH, VERIFY_EMAIL_PATH } from '@webbpulse/auth';
import { AuthProvider, type AnyAuthClient } from '@webbpulse/auth/react';
import { RequireAuth, RequireGuest } from '@webbpulse/auth/react-router';
import { OrgProvider } from '@webbpulse/tenancy/react';
import { Navigate, Route, Routes } from 'react-router-dom';
import { App, type AppProps } from './App';
import { AccountShell, SignOutButton } from './account/AccountScreen';
import {
  ForgotPasswordPage,
  ResetPasswordPage,
} from './account/PasswordResetPages';
import {
  CREATE_FIRST_ORG_PATH,
  CREATE_ORG_PATH,
  FORGOT_PASSWORD_PATH,
  SIGN_IN_PATH,
  SIGN_UP_PATH,
} from './account/paths';
import { SignInPage } from './account/SignInPage';
import { SignUpPage } from './account/SignUpPage';
import { VerifyEmailPage } from './account/VerifyEmailPage';
import { PROFILE_PATH, type CreateOrg } from './orgs/client';
import { CreateOrgPage } from './orgs/CreateOrgPage';
import { ErrorNotice, Loading } from './ui/Status';

/** The `localStorage` key that remembers the last org. */
const ORG_STORAGE_KEY = 'spanwake.org';

/** Shown while the session or the user's orgs load. */
const LOADING = (
  <AccountShell>
    <Loading label="Loading the console" />
  </AccountShell>
);

/** Props for {@link Root}. */
export interface RootProps extends AppProps {
  /** The session every request takes its access token from. */
  readonly auth: AnyAuthClient;
  /** The API client the org list is read through. */
  readonly orgList: ApiClient;
  /** Creates an org. */
  readonly createOrg: CreateOrg;
  /** The origin the identity routes sit on. */
  readonly identityOrigin: string;
}

/**
 * The console behind its session: the account screens for a visitor, creating
 * an org for a user who has none, and otherwise the console in the user's
 * current org.
 *
 * @param props - The session, the org calls and the console's clients.
 * @returns The routed page.
 */
export function Root({
  auth,
  orgList,
  createOrg,
  identityOrigin,
  queryClientFor,
  projects,
  catalog,
  errors,
}: RootProps) {
  return (
    <AuthProvider client={auth}>
      <Routes>
        <Route
          element={
            <RequireGuest
              home="/"
              signInPath={SIGN_IN_PATH}
              identityOrigin={identityOrigin}
              fallback={LOADING}
            />
          }
        >
          <Route path={SIGN_IN_PATH} element={<SignInPage />} />
          <Route path={SIGN_UP_PATH} element={<SignUpPage />} />
          <Route path={FORGOT_PASSWORD_PATH} element={<ForgotPasswordPage />} />
        </Route>
        <Route path={VERIFY_EMAIL_PATH} element={<VerifyEmailPage />} />
        <Route path={RESET_PASSWORD_PATH} element={<ResetPasswordPage />} />
        <Route
          element={<RequireAuth signInPath={SIGN_IN_PATH} fallback={LOADING} />}
        >
          <Route
            path={CREATE_FIRST_ORG_PATH}
            element={<CreateOrgPage createOrg={createOrg} first />}
          />
          <Route
            path={CREATE_ORG_PATH}
            element={<CreateOrgPage createOrg={createOrg} first={false} />}
          />
          <Route
            path="*"
            element={
              <OrgProvider
                client={orgList}
                path={PROFILE_PATH}
                storageKey={ORG_STORAGE_KEY}
                loading={LOADING}
                empty={<Navigate to={CREATE_FIRST_ORG_PATH} replace />}
                renderError={(_error, retry) => (
                  <OrgsUnavailable retry={retry} />
                )}
              >
                <App
                  queryClientFor={queryClientFor}
                  projects={projects}
                  catalog={catalog}
                  errors={errors}
                />
              </OrgProvider>
            }
          />
        </Route>
      </Routes>
    </AuthProvider>
  );
}

/** Props for {@link OrgsUnavailable}. */
interface OrgsUnavailableProps {
  /** Reads the org list again. */
  readonly retry: () => void;
}

/**
 * Says the user's orgs could not be read, with a way to try again.
 *
 * @param props - The retry.
 * @returns The page.
 */
function OrgsUnavailable({ retry }: OrgsUnavailableProps) {
  return (
    <AccountShell actions={<SignOutButton />}>
      <ErrorNotice message="Your orgs could not be loaded." />
      <button type="button" className="sw-button" onClick={retry}>
        Try again
      </button>
    </AccountShell>
  );
}
