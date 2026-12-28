"""Spanwake's settings, on top of the shared package's base.

Nothing here is a secret, so constructing the settings reads no AWS.
"""

from __future__ import annotations

from functools import lru_cache

from webbpulse.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Spanwake's settings, read from the environment case-insensitively.

    Attributes:
        dynamodb_table_prefix: The prefix every physical table name starts with.
        dynamodb_endpoint_url: A DynamoDB Local endpoint, or None to reach AWS.
        ingest_firehose_stream_prefix: The Firehose stream name prefix ingest writes to, `<prefix>-logs` and
            `<prefix>-spans`; empty keeps ingested rows in memory.
        telemetry_bucket_name: The bucket holding stored telemetry, which compaction rewrites; empty where
            no bucket exists.
        telemetry_athena_workgroup: The Athena workgroup the query API runs statements in; empty refuses every query.
        telemetry_glue_database: The Glue database holding the `logs` and `spans` tables; empty refuses every query.
        identity_enabled: Whether the API serves the console's sign-in under `/api/auth`. Off until the
            identity tables, signing keys and `IDENTITY_*` variables exist.
        ses_verified_recipients: The only addresses identity mail may go to while SES is in its sandbox;
            empty allows every address.
    """

    dynamodb_table_prefix: str = "spanwake-local"
    dynamodb_endpoint_url: str | None = None
    ingest_firehose_stream_prefix: str = ""
    telemetry_bucket_name: str = ""
    telemetry_athena_workgroup: str = ""
    telemetry_glue_database: str = ""
    identity_enabled: bool = False
    ses_verified_recipients: frozenset[str] = frozenset()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings, built on first use rather than at import.

    Returns:
        The cached settings instance.
    """
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings, for tests that change the environment."""
    get_settings.cache_clear()
