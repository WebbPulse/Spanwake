"""A user with no org signs in through the deployed console, creates one and lands in it.

It runs on staging only. A production or local run is read-only, which skips every case marked
`e2e_writes`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect
from webbpulse.e2e.browser import sign_in

from e2e.tenant import newcomer_org_slug

if TYPE_CHECKING:
    from playwright.sync_api import Page
    from webbpulse.e2e import E2EEnvironment, LoginForm
    from webbpulse.e2e.ephemeral import Credentials

pytestmark = pytest.mark.e2e_writes


def test_a_user_with_no_org_creates_one_and_lands_in_it(
    page: Page, login_form: LoginForm, e2e_env: E2EEnvironment, newcomer: Credentials
) -> None:
    """The first org's page opens at a URL carrying its slug, and reloading that URL opens it again."""
    slug = newcomer_org_slug(e2e_env.run_id)
    sign_in(page, login_form, e2e_env, newcomer)
    page.get_by_label("Name", exact=True).fill(slug)
    expect(page.get_by_label("Short name")).to_have_value(slug)
    page.get_by_role("button", name="Create org").click()

    in_the_org = re.compile(rf"/o/{re.escape(slug)}\?view=projects$")
    expect(page).to_have_url(in_the_org, timeout=e2e_env.browser_timeout_ms)
    expect(page.get_by_text("No projects yet.")).to_be_visible(timeout=e2e_env.browser_timeout_ms)
    expect(page.get_by_role("combobox", name="Org").locator("option:checked")).to_have_text(slug)

    page.reload()
    expect(page.get_by_text("No projects yet.")).to_be_visible(timeout=e2e_env.browser_timeout_ms)
    expect(page).to_have_url(in_the_org)
