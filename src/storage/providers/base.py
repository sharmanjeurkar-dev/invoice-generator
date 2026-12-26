"""
Abstract Base Interface & Exceptions for Firm Cloud Ledger Providers.

Every concrete cloud spreadsheet integration (Google Sheets today, Microsoft
Excel Online in the future) subclasses `BaseFirmStorageProvider` so that the
FastAPI routes in `src/api/api.py` never depend on vendor-specific APIs or SQL.
"""

from abc import ABC, abstractmethod
from typing import List, Optional

from src.storage.providers.models import (
    ClientRecord,
    StorageConnectionContext,
    TransactionRecord,
    TransactionType,
    WorkbookInitializationResult,
)


class CloudStorageError(Exception):
    """Base exception for all external cloud spreadsheet storage failures."""


class StorageAuthenticationError(CloudStorageError):
    """
    Raised when the lawyer's short-lived OAuth access token is missing, expired,
    or lacks permission to read/write the firm's spreadsheet (HTTP 401 / 403).
    """


class WorkbookNotConfiguredError(CloudStorageError):
    """
    Raised when a firm has not yet linked a spreadsheet (`workbook_id` is missing)
    or the referenced spreadsheet no longer exists in their cloud drive (HTTP 404).
    """


class StorageRateLimitError(CloudStorageError):
    """Raised when the upstream cloud API throttles requests (HTTP 429)."""


class BaseFirmStorageProvider(ABC):
    """
    Vendor-neutral contract for storing and retrieving a law firm's client
    directory and financial ledger rows inside their own cloud spreadsheet.
    """

    def __init__(self, connection_context: StorageConnectionContext) -> None:
        if not connection_context.access_token or not connection_context.access_token.strip():
            raise StorageAuthenticationError(
                "Missing cloud storage OAuth access token. Please connect your cloud account."
            )
        self.connection_context = connection_context

    def require_workbook_id(self) -> str:
        """Returns the configured `workbook_id` or raises `WorkbookNotConfiguredError`."""
        workbook_id = (self.connection_context.workbook_id or "").strip()
        if not workbook_id:
            raise WorkbookNotConfiguredError(
                "No ledger spreadsheet is linked to this firm yet. "
                "Please initialize or link a spreadsheet in Firm Settings."
            )
        return workbook_id

    @abstractmethod
    async def initialize_firm_workbook(
        self, firm_name: str
    ) -> WorkbookInitializationResult:
        """
        Creates a brand-new ledger workbook in the firm's cloud drive (or
        prepares the existing `workbook_id` if already set on `connection_context`)
        with `Clients` and `Transactions` tabs and canonical column headers.
        """

    @abstractmethod
    async def ensure_workbook_tabs_exist(self) -> WorkbookInitializationResult:
        """
        Verifies an existing `workbook_id` is accessible and ensures both the
        `Clients` and `Transactions` tabs and header rows are present.
        """

    @abstractmethod
    async def list_all_clients(self) -> List[ClientRecord]:
        """Fetches all client rows from the `Clients` worksheet tab."""

    @abstractmethod
    async def search_clients_for_prompt(
        self, prompt_text: str, max_results: int = 50
    ) -> List[ClientRecord]:
        """
        Returns clients whose names appear inside `prompt_text` (or contain
        `prompt_text`, case-insensitive), merged with up to `max_results`
        alphabetically sorted clients for LLM prompt enrichment.
        """

    @abstractmethod
    async def upsert_client_record(self, client_record: ClientRecord) -> bool:
        """
        Inserts a new client into `Clients` if no case-insensitive name match
        exists. If the client already exists and is missing an email while
        `client_record.email` is provided, backfills the email.

        Returns:
            True if a new client row was inserted, False if an existing profile was kept.
        """

    @abstractmethod
    async def update_existing_client(
        self,
        client_name: str,
        address_line1: str,
        address_line2: str = "",
        address_line3: str = "",
        new_email: Optional[str] = None,
    ) -> bool:
        """
        Updates the address (and optional email) of an existing client matched
        case-insensitively by `client_name`.

        Returns:
            True if a matching client was found and updated, False otherwise.
        """

    @abstractmethod
    async def get_client_email_by_name(self, client_name: str) -> Optional[str]:
        """Looks up a client's saved email address by case-insensitive name match."""

    @abstractmethod
    async def upsert_financial_transaction(
        self, transaction_record: TransactionRecord
    ) -> None:
        """
        Upserts an `EARNING` or `EXPENSE` row into the `Transactions` tab.
        If a row with the same `invoice_id` already exists, overwrites that row;
        otherwise appends a new row atomically at the bottom of the tab.
        """

    @abstractmethod
    async def get_transaction_by_invoice_id(
        self,
        invoice_id: str,
        expected_type: Optional[TransactionType] = None,
    ) -> Optional[TransactionRecord]:
        """
        Finds a single transaction by exact (case-insensitive) `invoice_id`
        match, optionally filtered by `expected_type` (e.g., `'EARNING'`).
        """

    @abstractmethod
    async def list_all_transactions(self) -> List[TransactionRecord]:
        """Fetches all ledger rows from the `Transactions` worksheet tab."""
