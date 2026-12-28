"""The connections domain's own settings, read from `CONNECTIONS_`-prefixed environment variables.

Nothing here is a secret: both OAuth clients are public clients that prove themselves with PKCE.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class ConnectionsSettings(BaseSettings):
    """Where credentials are sealed and which OAuth clients Spanwake is.

    Attributes:
        tenant_cmk_arn: The pooled tenant KMS key; empty refuses every route that touches a credential.
        key_store_table: The physical name of the table holding each org's wrapped key.
        oauth_redirect_url: The console page both providers send the caller back to.
        standupless_api_url: The Standupless API's origin.
        standupless_client_id: Spanwake's client id at Standupless; empty refuses connecting it.
        linear_client_id: Spanwake's client id at Linear; empty refuses connecting it.
    """

    model_config = SettingsConfigDict(env_prefix="CONNECTIONS_", case_sensitive=False, extra="ignore")

    tenant_cmk_arn: str = ""
    key_store_table: str = ""
    oauth_redirect_url: str = ""
    standupless_api_url: str = "https://api.standupless.dev"
    standupless_client_id: str = ""
    linear_client_id: str = ""


@lru_cache(maxsize=1)
def get_connections_settings() -> ConnectionsSettings:
    """Return the process-wide connections settings, built on first use.

    Returns:
        The cached settings.
    """
    return ConnectionsSettings()
