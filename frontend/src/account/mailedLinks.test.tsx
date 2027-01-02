import { configure, fireEvent, screen } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import {
  FAKE_LINK_TOKEN,
  FAKE_PASSWORD,
  FakeApi,
  INVALID_LINK,
  openConsole,
} from '../test/FakeApi';
import { UNREACHABLE } from './useSubmission';

beforeAll(() => {
  configure({ reactStrictMode: true });
});

afterEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
});

afterAll(() => {
  configure({ reactStrictMode: false });
});

describe('password reset link', () => {
  it('is still held when an unanswered submit is tried again', async () => {
    const api = new FakeApi({ signedIn: false });
    api.linksUnreachable = true;
    openConsole(`/reset-password?token=${FAKE_LINK_TOKEN}`, api);
    for (const label of ['New password', 'Repeat the new password']) {
      fireEvent.change(screen.getByLabelText(label), {
        target: { value: FAKE_PASSWORD },
      });
    }
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }));
    expect(await screen.findByText(UNREACHABLE)).toBeInTheDocument();
    expect(window.location.href).not.toContain(FAKE_LINK_TOKEN);

    api.linksUnreachable = false;
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }));

    expect(
      await screen.findByText(/^Your password is changed/)
    ).toBeInTheDocument();
    expect(
      api.callsTo('/api/auth/reset/confirm').map((call) => call.body)
    ).toEqual([
      expect.objectContaining({ token: FAKE_LINK_TOKEN }),
      expect.objectContaining({ token: FAKE_LINK_TOKEN }),
    ]);
  });

  it('leaves the URL on mount and is still spent on submit', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole(
      `/reset-password?lang=en&token=${FAKE_LINK_TOKEN}&from=mail`,
      api
    );

    expect(window.location.href).not.toContain(FAKE_LINK_TOKEN);
    expect(window.location.pathname).toBe('/reset-password');
    expect(window.location.search).toBe('?lang=en&from=mail');

    for (const label of ['New password', 'Repeat the new password']) {
      fireEvent.change(screen.getByLabelText(label), {
        target: { value: FAKE_PASSWORD },
      });
    }
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }));

    expect(
      await screen.findByText(/^Your password is changed/)
    ).toBeInTheDocument();
    const sent = api.callsTo('/api/auth/reset/confirm');
    expect(sent).toHaveLength(1);
    expect(sent[0]?.body).toMatchObject({ token: FAKE_LINK_TOKEN });
  });
});

describe('email verification link', () => {
  it('is still held when an unanswered attempt is tried again', async () => {
    const api = new FakeApi({ signedIn: false });
    api.linksUnreachable = true;
    openConsole(`/verify-email?token=${FAKE_LINK_TOKEN}`, api);
    expect(await screen.findByText(UNREACHABLE)).toBeInTheDocument();
    expect(window.location.href).not.toContain(FAKE_LINK_TOKEN);

    api.linksUnreachable = false;
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(
      await screen.findByText(/^Your email address is verified/)
    ).toBeInTheDocument();
    expect(
      api.callsTo('/api/auth/verify-email/confirm').map((call) => call.body)
    ).toEqual([{ token: FAKE_LINK_TOKEN }, { token: FAKE_LINK_TOKEN }]);
  });

  it('leaves the URL on mount and is still spent once', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole(`/verify-email?token=${FAKE_LINK_TOKEN}&from=mail`, api);

    expect(window.location.href).not.toContain(FAKE_LINK_TOKEN);
    expect(window.location.pathname).toBe('/verify-email');
    expect(window.location.search).toBe('?from=mail');

    expect(
      await screen.findByText(/^Your email address is verified/)
    ).toBeInTheDocument();
    const sent = api.callsTo('/api/auth/verify-email/confirm');
    expect(sent).toHaveLength(1);
    expect(sent[0]?.body).toMatchObject({ token: FAKE_LINK_TOKEN });
  });

  it('stays out of the URL when the link is refused', async () => {
    const api = new FakeApi({ signedIn: false });
    openConsole('/verify-email?token=spent-token', api);

    expect(await screen.findByText(INVALID_LINK)).toBeInTheDocument();
    expect(window.location.href).not.toContain('spent-token');
    expect(window.location.pathname).toBe('/verify-email');
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  });
});
