"""FastAPI dependencies and process-wide singletons for the connections domain."""

from __future__ import annotations

from functools import lru_cache
from typing import Final

from webbpulse.dynamodb import Repository
from webbpulse.tenancy import PooledKeyProvider, TenantKeyring, boto3_kms_client
from webbpulse.tenancy.store import DynamoKekStore

from app.db import repository
from app.domains.connections.outbound import Outbound
from app.domains.connections.providers import build_providers
from app.domains.connections.service import ConnectionService
from app.domains.connections.settings import ConnectionsSettings, get_connections_settings
from app.domains.connections.store import DynamoConnectionStore
from app.domains.connections.vault import CredentialVault
from app.settings import get_settings

PRODUCT: Final = "spanwake"
"""The product bound into every org key's KMS encryption context, which the key policy requires."""


@lru_cache(maxsize=1)
def get_connection_store() -> DynamoConnectionStore:
    """Return the process-wide connection store, over the main table.

    Returns:
        The store.
    """
    return DynamoConnectionStore(repository(get_settings()))


def build_keyring(settings: ConnectionsSettings) -> TenantKeyring | None:
    """Build the keyring the settings describe.

    Args:
        settings: The connections settings.

    Returns:
        The keyring over the pooled KMS key, or None when no key or key store is set.
    """
    if not settings.tenant_cmk_arn or not settings.key_store_table:
        return None
    keys = Repository(settings.key_store_table, prefix="", endpoint_url=get_settings().dynamodb_endpoint_url)
    provider = PooledKeyProvider(
        boto3_kms_client(), DynamoKekStore(keys), product=PRODUCT, cmk_arn=settings.tenant_cmk_arn
    )
    return TenantKeyring(provider, product=PRODUCT, s3_cmk_arn=settings.tenant_cmk_arn)


@lru_cache(maxsize=1)
def get_connection_service() -> ConnectionService:
    """Return the process-wide connection service.

    Returns:
        The service, which refuses to touch a credential where no key is configured.
    """
    settings = get_connections_settings()
    outbound = Outbound()
    return ConnectionService(
        store=get_connection_store(),
        vault=CredentialVault(build_keyring(settings)),
        providers=build_providers(settings, outbound),
        outbound=outbound,
    )
