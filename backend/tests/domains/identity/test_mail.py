"""The deployed build's identity mail: its routes and its per-recipient cap."""

from __future__ import annotations

import time
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

import boto3
import pytest
from fastapi.testclient import TestClient
from moto.core.models import DEFAULT_ACCOUNT_ID
from moto.ses.models import ses_backends
from webbpulse.identity import EmailMessage
from webbpulse.ratelimit import RATE_LIMIT_TABLE

from app.domains.identity.mail import (
    NOTICES_PER_RECIPIENT,
    REQUESTED_EMAILS_PER_RECIPIENT,
    build_capped_email_sender,
)
from app.domains.identity.router import build_identity_settings
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.identity.conftest import EMAIL_FROM

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource
    from webbpulse.identity import EmailSender

EMAIL: Final = "owner@example.com"
"""The address that signs up."""

PASSWORD: Final = "correct horse battery staple 42"  # noqa: S105
"""The new account's password."""

REGION: Final = "us-west-2"
"""The region the mocked SES client uses."""

EMAIL_ROUTES: Final = frozenset(
    {"/api/auth/verify-email", "/api/auth/verify-email/confirm", "/api/auth/reset", "/api/auth/reset/confirm"}
)
"""The routes the issuer declares only when it can send mail."""


@pytest.fixture
def mocked_ses(monkeypatch: pytest.MonkeyPatch, identity_environment: None) -> None:
    """Verify the from address in the mocked SES, so nothing reaches AWS.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        identity_environment: Switches the identity routes on inside the mocked AWS.
    """
    _ = identity_environment
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    boto3.client("sesv2").create_email_identity(EmailIdentity=EMAIL_FROM)


def sent_count() -> int:
    """Count the messages the mocked SES accepted.

    Returns:
        The count.
    """
    return len(ses_backends[DEFAULT_ACCOUNT_ID][REGION].sent_messages)


def deployed_sender() -> EmailSender:
    """Build the sender from the environment, as the deployed function does.

    Returns:
        The sender.
    """
    sender = build_capped_email_sender(get_settings(), build_identity_settings())
    assert sender is not None
    return sender


def message_to(address: str, purpose: str = "verify_email") -> EmailMessage:
    """Build an identity email.

    Args:
        address: The recipient.
        purpose: The tag naming the kind of mail.

    Returns:
        The message.
    """
    return EmailMessage(to=address, subject="Verify", text="Hi", html="<p>Hi</p>", tags={"purpose": purpose})


def test_a_from_address_mails_a_link_at_sign_up_and_again_on_request(mocked_ses: None) -> None:
    """With `IDENTITY_EMAIL_FROM` the deployed wiring mails a link, and asking for another answers 200."""
    _ = mocked_ses
    with TestClient(build_app([DOMAINS["identity"]]), base_url="https://testserver") as client:
        client.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD})
        after_sign_up = sent_count()
        resent = client.post("/api/auth/verify-email", json={"email": EMAIL})

    assert resent.status_code == HTTPStatus.OK, resent.text
    assert (after_sign_up, sent_count()) == (1, 2)


def test_without_a_from_address_there_are_no_email_routes(
    monkeypatch: pytest.MonkeyPatch, identity_environment: None
) -> None:
    """Without `IDENTITY_EMAIL_FROM` the issuer still serves sign-in and declares no email route."""
    _ = identity_environment
    monkeypatch.delenv("IDENTITY_EMAIL_FROM")
    app = build_app([DOMAINS["identity"]])

    assert not EMAIL_ROUTES & set(app.openapi()["paths"])
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/auth/verify-email", json={"email": EMAIL})
    assert response.status_code == HTTPStatus.NOT_FOUND


@pytest.mark.usefixtures("mocked_ses")
def test_requested_mail_and_notices_are_capped_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every kind of requested mail shares one cap, which leaves notices and other addresses alone."""
    now = time.time()
    monkeypatch.setattr("webbpulse.email_cap.time.time", lambda: now)
    sender = deployed_sender()
    for _attempt in range(REQUESTED_EMAILS_PER_RECIPIENT):
        for purpose in ("verify_email", "reset_password", "registration_notice", "change_email"):
            sender.send(message_to(EMAIL, purpose))
    assert sent_count() == REQUESTED_EMAILS_PER_RECIPIENT

    for _attempt in range(NOTICES_PER_RECIPIENT):
        for purpose in ("password_changed", "email_changed"):
            sender.send(message_to(EMAIL, purpose))
    assert sent_count() == REQUESTED_EMAILS_PER_RECIPIENT + NOTICES_PER_RECIPIENT

    sender.send(message_to("other@example.com"))
    assert sent_count() == REQUESTED_EMAILS_PER_RECIPIENT + NOTICES_PER_RECIPIENT + 1


@pytest.mark.usefixtures("mocked_ses")
@pytest.mark.parametrize("purpose", ["verify_email", "password_changed"])
def test_mail_that_cannot_be_counted_is_skipped(purpose: str, dynamodb_resource: DynamoDBServiceResource) -> None:
    """With the rate-limits table unreachable the send is skipped, and reported as not sent."""
    dynamodb_resource.Table(f"{get_settings().dynamodb_table_prefix}-{RATE_LIMIT_TABLE}").delete()
    assert deployed_sender().send(message_to(EMAIL, purpose)) == ""
    assert sent_count() == 0
