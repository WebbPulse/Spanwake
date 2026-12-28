"""Delete what this workflow run's e2e suite left on staging: `python -m e2e.cleanup`.

The workflow runs it after the suite whether the suite passed, failed or was cancelled. It works
out every attempt's account from the run id, so no job hands it a credential.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Final

import boto3
from webbpulse.e2e.client import GATE_HEADER, E2EClient

from e2e.staging import StagingIdentity
from e2e.tenant import TenantError, console_run_id, derive_account, guarded, mask_in_runner_log, remove_run

if TYPE_CHECKING:
    from collections.abc import Mapping

REQUIRED: Final = (
    "AWS_REGION",
    "E2E_API_BASE_URL",
    "E2E_AUDIENCE",
    "E2E_ENVIRONMENT",
    "E2E_GATE_SSM_PARAMETER",
    "E2E_ISSUER",
    "E2E_KMS_KEY_ID",
    "GITHUB_RUN_ATTEMPT",
    "GITHUB_RUN_ID",
)
"""The variables the workflow sets."""


def run_ids(environ: Mapping[str, str]) -> list[str]:
    """List the run ids of every attempt of this workflow run so far, the console journey's included.

    Args:
        environ: The process environment.

    Returns:
        Each attempt's id, as the suite's `E2E_RUN_ID` spells it, and its console journey's.
    """
    attempts = [f"{environ['GITHUB_RUN_ID']}-{attempt}" for attempt in range(1, int(environ["GITHUB_RUN_ATTEMPT"]) + 1)]
    return [run_id for attempt in attempts for run_id in (attempt, console_run_id(attempt))]


def clean_up(client: E2EClient, identity: StagingIdentity, ids: list[str]) -> list[str]:
    """Remove every attempt's tenant, carrying on past one that fails.

    Args:
        client: A client carrying no identity.
        identity: Staging's identity key.
        ids: The run ids to remove.

    Returns:
        What could not be removed, one line each.
    """
    failures: list[str] = []
    for run_id in ids:
        try:
            account = derive_account(identity.signer(), run_id)
            remove_run(client, account, mint_admin=identity.mint_admin, mask=mask_in_runner_log)
        except TenantError as error:
            failures.append(f"{run_id}: {error}")
    return failures


def connect(environ: Mapping[str, str]) -> tuple[E2EClient, StagingIdentity]:
    """Build the client and identity the environment describes.

    Args:
        environ: The process environment.

    Returns:
        The client, which passes staging's access gate, and the identity key.

    Raises:
        TenantError: When a variable is missing or the gate header cannot be read.
    """
    missing = [name for name in REQUIRED if not environ.get(name)]
    if missing:
        msg = f"Missing: {', '.join(missing)}."
        raise TenantError(msg)
    session = boto3.session.Session(region_name=environ["AWS_REGION"])
    identity = StagingIdentity(
        kms=session.client("kms"),
        key_id=environ["E2E_KMS_KEY_ID"],
        environment=environ["E2E_ENVIRONMENT"],
        issuer=environ["E2E_ISSUER"],
        audience=environ["E2E_AUDIENCE"],
    )
    with guarded("Reading the access gate header"):
        parameter = session.client("ssm").get_parameter(Name=environ["E2E_GATE_SSM_PARAMETER"], WithDecryption=True)
        gate = str(parameter["Parameter"]["Value"])
        mask_in_runner_log(gate)
        client = E2EClient(base_url=environ["E2E_API_BASE_URL"], gate_headers={GATE_HEADER: gate}, per_minute=0)
        return client, identity


def main(environ: Mapping[str, str]) -> int:
    """Clean up after this workflow run and say how it went.

    Args:
        environ: The process environment.

    Returns:
        The exit status: 1 when anything could be left behind.
    """
    try:
        client, identity = connect(environ)
        ids = run_ids(environ)
        with client:
            failures = clean_up(client, identity, ids)
    except TenantError as error:
        failures = [str(error)]
        ids = []
    for failure in failures:
        sys.stdout.write(f"::error::The e2e cleanup failed. {failure}\n")
    if failures:
        return 1
    sys.stdout.write(f"Nothing is left of {', '.join(ids)}.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(os.environ))
