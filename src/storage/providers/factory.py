"""
Provider Factory for Firm Cloud Ledger Adapters.

Centralizes instantiation of `BaseFirmStorageProvider` implementations so API
routes remain decoupled from vendor-specific classes. Currently routes `"google"`
to `GoogleSheetsStorageProvider` while keeping the `"microsoft"` slot reserved
for future Microsoft Excel Online integration.
"""

from typing import Optional

import httpx

from src.storage.providers.base import BaseFirmStorageProvider, CloudStorageError
from src.storage.providers.google_provider import GoogleSheetsStorageProvider
from src.storage.providers.models import StorageConnectionContext


def create_firm_storage_provider(
    connection_context: StorageConnectionContext,
    http_transport: Optional[httpx.AsyncBaseTransport] = None,
) -> BaseFirmStorageProvider:
    """
    Returns the concrete `BaseFirmStorageProvider` matching
    `connection_context.provider`.
    """
    normalized_provider = (connection_context.provider or "google").strip().lower()

    if normalized_provider == "google":
        return GoogleSheetsStorageProvider(
            connection_context=connection_context,
            http_transport=http_transport,
        )

    if normalized_provider == "microsoft":
        raise CloudStorageError(
            "Microsoft Excel storage is not enabled yet in this build. "
            "Please select Google Sheets as your ledger provider."
        )

    raise CloudStorageError(
        f"Unsupported cloud ledger provider '{connection_context.provider}'. "
        "Expected 'google'."
    )
