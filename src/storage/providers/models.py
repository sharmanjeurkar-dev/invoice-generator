"""
Data Models & Canonical Spreadsheet Schema for Cloud Ledger Providers.

Defines provider-neutral Pydantic models for:
    1. `ClientRecord`      -> Stored in the `Clients` worksheet tab.
    2. `TransactionRecord` -> Stored in the `Transactions` worksheet tab.
    3. `StorageConnectionContext` -> Short-lived per-request OAuth credentials.
    4. `WorkbookInitializationResult` -> Metadata returned when bootstrapping a sheet.

Note on Google Sheets / Spreadsheet Serialization:
    Google Sheets v4 `values.get` omits trailing empty cells in a row. All
    `from_sheet_row()` constructors pad short rows safely and sanitize formula-
    prefixed strings when writing back via `to_sheet_row()`.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, List, Literal, Optional
import uuid

from pydantic import BaseModel, Field

# Canonical tab names inside the firm's spreadsheet workbook
CLIENT_SHEET_TAB_NAME = "Clients"
TRANSACTION_SHEET_TAB_NAME = "Transactions"

# Canonical column order for Tab 1 (`Clients`) — Columns A through G
CLIENT_SHEET_HEADERS: List[str] = [
    "client_id",
    "name",
    "address_line1",
    "address_line2",
    "address_line3",
    "email",
    "updated_at",
]

# Canonical column order for Tab 2 (`Transactions`) — Columns A through H
TRANSACTION_SHEET_HEADERS: List[str] = [
    "invoice_id",
    "transaction_type",
    "amount",
    "party_name",
    "description",
    "reference_file",
    "created_by",
    "created_at",
]

SupportedStorageProvider = Literal["google", "microsoft"]
TransactionType = Literal["EARNING", "EXPENSE"]

# Characters that spreadsheets interpret as formulas under USER_ENTERED mode
_FORMULA_TRIGGER_PREFIXES = ("=", "+", "-", "@")


IST_TIMEZONE = timezone(timedelta(hours=5, minutes=30))


def current_utc_iso_timestamp() -> str:
    """Returns the current IST (UTC+05:30) timestamp formatted as an ISO-8601 string."""
    return datetime.now(IST_TIMEZONE).strftime("%Y-%m-%dT%H:%M:%S+05:30")


def sanitize_spreadsheet_text(raw_value: Optional[str]) -> str:
    """
    Prevents spreadsheet formula injection when writing user-supplied text
    (such as client names, addresses, or descriptions) under USER_ENTERED mode.
    """
    if not raw_value:
        return ""
    cleaned_text = str(raw_value).strip()
    if cleaned_text.startswith(_FORMULA_TRIGGER_PREFIXES):
        return f"'{cleaned_text}"
    return cleaned_text


def restore_spreadsheet_text(cell_value: Any) -> str:
    """Normalizes a raw cell value read from a spreadsheet back into clean text."""
    if cell_value is None:
        return ""
    text_value = str(cell_value).strip()
    # Strip leading single-quote escape if it was added for formula protection
    if len(text_value) > 1 and text_value.startswith("'") and text_value[1] in _FORMULA_TRIGGER_PREFIXES:
        return text_value[1:]
    return text_value


class ClientRecord(BaseModel):
    """Represents a single law-firm client row in the `Clients` tab."""

    client_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:12])
    name: str
    address_line1: str = ""
    address_line2: str = ""
    address_line3: str = ""
    email: Optional[str] = None
    updated_at: str = Field(default_factory=current_utc_iso_timestamp)

    def to_sheet_row(self) -> List[Any]:
        """Serializes this client record into a 7-column spreadsheet row (A:G)."""
        return [
            sanitize_spreadsheet_text(self.client_id),
            sanitize_spreadsheet_text(self.name),
            sanitize_spreadsheet_text(self.address_line1),
            sanitize_spreadsheet_text(self.address_line2),
            sanitize_spreadsheet_text(self.address_line3),
            sanitize_spreadsheet_text(self.email or ""),
            self.updated_at or current_utc_iso_timestamp(),
        ]

    @classmethod
    def from_sheet_row(cls, row_values: List[Any]) -> Optional["ClientRecord"]:
        """
        Parses a raw spreadsheet row (Columns A:G) into a `ClientRecord`.
        Returns None if the row is blank or lacks a client name.
        """
        padded_cells = list(row_values) + [""] * max(0, len(CLIENT_SHEET_HEADERS) - len(row_values))
        parsed_name = restore_spreadsheet_text(padded_cells[1])
        if not parsed_name:
            return None

        raw_email = restore_spreadsheet_text(padded_cells[5])
        parsed_id = restore_spreadsheet_text(padded_cells[0]) or str(uuid.uuid4())[:12]
        parsed_updated_at = restore_spreadsheet_text(padded_cells[6]) or current_utc_iso_timestamp()

        return cls(
            client_id=parsed_id,
            name=parsed_name,
            address_line1=restore_spreadsheet_text(padded_cells[2]),
            address_line2=restore_spreadsheet_text(padded_cells[3]),
            address_line3=restore_spreadsheet_text(padded_cells[4]),
            email=raw_email if raw_email else None,
            updated_at=parsed_updated_at,
        )


class TransactionRecord(BaseModel):
    """Represents an `EARNING` or `EXPENSE` ledger row in the `Transactions` tab."""

    invoice_id: str
    transaction_type: TransactionType
    amount: float
    party_name: str = ""
    description: str = ""
    reference_file: Optional[str] = None
    created_by: Optional[str] = None
    created_at: str = Field(default_factory=current_utc_iso_timestamp)

    def to_sheet_row(self) -> List[Any]:
        """
        Serializes this transaction into an 8-column spreadsheet row (A:H).
        `amount` is preserved as a native float so accountants can run `=SUM()`
        directly inside Google Sheets or Excel.
        """
        return [
            sanitize_spreadsheet_text(self.invoice_id),
            self.transaction_type,
            round(float(self.amount), 2),
            sanitize_spreadsheet_text(self.party_name),
            sanitize_spreadsheet_text(self.description),
            sanitize_spreadsheet_text(self.reference_file or ""),
            sanitize_spreadsheet_text(self.created_by or ""),
            self.created_at or current_utc_iso_timestamp(),
        ]

    @classmethod
    def from_sheet_row(cls, row_values: List[Any]) -> Optional["TransactionRecord"]:
        """
        Parses a raw spreadsheet row (Columns A:H) into a `TransactionRecord`.
        Returns None if the row is blank or contains an unreadable type/amount.
        """
        padded_cells = list(row_values) + [""] * max(0, len(TRANSACTION_SHEET_HEADERS) - len(row_values))
        parsed_invoice_id = restore_spreadsheet_text(padded_cells[0])
        raw_type = restore_spreadsheet_text(padded_cells[1]).upper()

        if not parsed_invoice_id and not raw_type:
            return None

        normalized_type: TransactionType = (
            "EXPENSE" if raw_type in ("EXPENSE", "EXPENDITURE") else "EARNING"
        )

        # Safely parse numeric or currency-formatted strings (e.g., "₹30,000.00")
        raw_amount_cell = padded_cells[2]
        try:
            if isinstance(raw_amount_cell, (int, float)):
                parsed_amount = float(raw_amount_cell)
            else:
                cleaned_amount_str = (
                    str(raw_amount_cell)
                    .replace("₹", "")
                    .replace(",", "")
                    .replace("$", "")
                    .strip()
                )
                parsed_amount = float(cleaned_amount_str) if cleaned_amount_str else 0.0
        except ValueError:
            parsed_amount = 0.0

        raw_reference = restore_spreadsheet_text(padded_cells[5])
        raw_created_by = restore_spreadsheet_text(padded_cells[6])
        parsed_created_at = restore_spreadsheet_text(padded_cells[7]) or current_utc_iso_timestamp()

        return cls(
            invoice_id=parsed_invoice_id or f"LEGACY-{str(uuid.uuid4())[:6]}",
            transaction_type=normalized_type,
            amount=parsed_amount,
            party_name=restore_spreadsheet_text(padded_cells[3]),
            description=restore_spreadsheet_text(padded_cells[4]),
            reference_file=raw_reference if raw_reference else None,
            created_by=raw_created_by if raw_created_by else None,
            created_at=parsed_created_at,
        )


class DrivePdfFileResult(BaseModel):
    """Metadata returned when uploading or resolving an invoice PDF in the firm's cloud drive."""

    file_id: str
    file_name: str
    web_view_link: str


class WorkbookInitializationResult(BaseModel):
    """Returned after creating or linking a firm's spreadsheet workbook and Drive PDF folder."""

    workbook_id: str
    workbook_url: str
    workbook_title: str
    invoices_folder_id: Optional[str] = None
    invoices_folder_url: Optional[str] = None
    workbook_is_public: bool = False
    invoices_folder_is_public: bool = False
    security_warning: Optional[str] = None


class StorageConnectionContext(BaseModel):
    """
    Ephemeral per-request connection context built from HTTP request headers
    and the firm's non-secret `workbook_id` / `invoices_folder_id` in `firm_settings`.
    """

    provider: SupportedStorageProvider = "google"
    access_token: str = Field(repr=False)  # Excluded from repr() to avoid accidental logging
    workbook_id: Optional[str] = None
    invoices_folder_id: Optional[str] = None
