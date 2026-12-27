"""The projects domain's own settings, read from `PROJECTS_`-prefixed environment variables."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProjectsSettings(BaseSettings):
    """Where ingest keys are sent, and how long the ingest path trusts what it last read.

    Attributes:
        ingest_host: The host OTLP and Sentry SDKs send to, which every DSN names.
        key_cache_seconds: How long a resolved key is trusted before it is read again, which
            bounds how long a revoked key keeps ingesting.
        miss_cache_seconds: How long an unknown key is remembered as unknown.
        usage_cache_seconds: How long the shared usage counter trusts the open hour's total
            before reading it again, which bounds how far past its quota a tenant can run.
        cache_entries: The most keys, and separately the most projects, held in each cache.
    """

    model_config = SettingsConfigDict(env_prefix="PROJECTS_", case_sensitive=False, extra="ignore")

    ingest_host: str = "ingest.spanwake.dev"
    key_cache_seconds: float = Field(default=30.0, ge=0)
    miss_cache_seconds: float = Field(default=5.0, ge=0)
    usage_cache_seconds: float = Field(default=10.0, ge=0)
    cache_entries: int = Field(default=10_000, gt=0)


@lru_cache(maxsize=1)
def get_projects_settings() -> ProjectsSettings:
    """Return the process-wide projects settings, built on first use.

    Returns:
        The cached settings.
    """
    return ProjectsSettings()
