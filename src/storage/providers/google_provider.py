"""
Google Sheets v4 Cloud Ledger Provider Implementation.

Stores and retrieves all firm client profiles (`Clients` tab) and financial
transactions (`Transactions` tab) directly inside a Google Spreadsheet owned by
the law firm's Google account.

Authentication & Zero-Access Privacy:
    - Uses ONLY the lawyer's short-lived OAuth 2.0 Bearer access token passed
      in-memory per HTTP request.
    - No Google refresh tokens, service-account keys, client records, or rupee
      amounts are ever written to Supabase or local logs.
"""

from typing import Any, Dict, List, Optional, Tuple
import json
import os
import re
from urllib.parse import quote
import uuid

import httpx

from src.storage.providers.base import (
    BaseFirmStorageProvider,
    CloudStorageError,
    StorageAuthenticationError,
    StorageRateLimitError,
    WorkbookNotConfiguredError,
)
from src.storage.providers.models import (
    CLIENT_SHEET_HEADERS,
    CLIENT_SHEET_TAB_NAME,
    TRANSACTION_SHEET_HEADERS,
    TRANSACTION_SHEET_TAB_NAME,
    ClientRecord,
    DrivePdfFileResult,
    StorageConnectionContext,
    TransactionRecord,
    TransactionType,
    WorkbookInitializationResult,
    current_utc_iso_timestamp,
)

GOOGLE_SHEETS_API_BASE_URL = "https://sheets.googleapis.com/v4/spreadsheets"
GOOGLE_DRIVE_FILES_API_URL = "https://www.googleapis.com/drive/v3/files"
GOOGLE_DRIVE_UPLOAD_API_URL = "https://www.googleapis.com/upload/drive/v3/files"
DEFAULT_HTTP_TIMEOUT_SECONDS = 25.0

# Ending spreadsheet column letters matching our header counts:
# - `Clients` tab has 7 columns (client_id .. updated_at) -> Columns A through G
# - `Transactions` tab has 8 columns (invoice_id .. created_at) -> Columns A through H
CLIENT_TAB_END_COLUMN = "G"
TRANSACTION_TAB_END_COLUMN = "H"


def extract_google_drive_file_id(reference_or_url: Optional[str]) -> Optional[str]:
    """
    Extracts a Google Drive `file_id` from:
      - `https://drive.google.com/file/d/<FILE_ID>/view`
      - `https://drive.google.com/open?id=<FILE_ID>` or `uc?id=<FILE_ID>`
      - A raw Google Drive file ID string (alphanumeric/dash/underscore, >= 15 chars, no `/` or `.pdf`)
    Returns None if `reference_or_url` is blank or a legacy local/Supabase filename.
    """
    cleaned = (reference_or_url or "").strip()
    if not cleaned:
        return None

    file_d_match = re.search(r"/file/d/([a-zA-Z0-9_-]{10,})", cleaned)
    if file_d_match:
        return file_d_match.group(1)

    query_id_match = re.search(r"[?&]id=([a-zA-Z0-9_-]{10,})", cleaned)
    if query_id_match:
        return query_id_match.group(1)

    # Raw Drive IDs never contain slashes or end with `.pdf`
    if (
        "/" not in cleaned
        and not cleaned.lower().endswith(".pdf")
        and re.fullmatch(r"[a-zA-Z0-9_-]{15,}", cleaned)
    ):
        return cleaned

    return None


def extract_google_spreadsheet_id(sheet_url_or_id: Optional[str]) -> Optional[str]:
    """Extracts a clean `spreadsheetId` from either a full Google Sheets URL or raw ID."""
    cleaned = (sheet_url_or_id or "").strip()
    if not cleaned:
        return None
    url_match = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]{10,})", cleaned)
    if url_match:
        return url_match.group(1)
    if "/" not in cleaned and re.fullmatch(r"[a-zA-Z0-9_-]{10,}", cleaned):
        return cleaned
    return None


def extract_google_drive_folder_id(folder_url_or_id: Optional[str]) -> Optional[str]:
    """Extracts a clean Drive `folder_id` from either a Google Drive folder URL or raw ID."""
    cleaned = (folder_url_or_id or "").strip()
    if not cleaned:
        return None
    folder_match = re.search(r"/folders/([a-zA-Z0-9_-]{10,})", cleaned)
    if folder_match:
        return folder_match.group(1)
    query_match = re.search(r"[?&]id=([a-zA-Z0-9_-]{10,})", cleaned)
    if query_match:
        return query_match.group(1)
    if "/" not in cleaned and re.fullmatch(r"[a-zA-Z0-9_-]{10,}", cleaned):
        return cleaned
    return None


def _escape_drive_query_literal(value: str) -> str:
    """Escapes backslashes and single quotes inside Google Drive `q=` search literals."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _normalize_drive_folder_name(raw_name: Optional[str], fallback: str) -> str:
    """Normalizes a firm, lawyer, or client display name into a clean Drive folder title."""
    cleaned = re.sub(r"[\\/]+", "-", (raw_name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or fallback


class GoogleSheetsStorageProvider(BaseFirmStorageProvider):
    """Concrete `BaseFirmStorageProvider` backed by Google Sheets REST API v4."""

    def __init__(
        self,
        connection_context: StorageConnectionContext,
        http_transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        super().__init__(connection_context)
        # Optional `http_transport` hook enables deterministic unit testing with MockTransport
        self._http_transport = http_transport

    def _build_auth_headers(self) -> Dict[str, str]:
        """Constructs per-request Bearer authorization headers."""
        return {
            "Authorization": f"Bearer {self.connection_context.access_token}",
            "Content-Type": "application/json",
        }

    def _create_http_client(self) -> httpx.AsyncClient:
        """Creates an async HTTP client configured with timeout and auth headers."""
        return httpx.AsyncClient(
            headers=self._build_auth_headers(),
            timeout=httpx.Timeout(DEFAULT_HTTP_TIMEOUT_SECONDS),
            transport=self._http_transport,
        )

    @staticmethod
    def _raise_for_google_api_error(response: httpx.Response, operation_label: str) -> None:
        """Translates Google Sheets HTTP error codes into typed domain exceptions."""
        if response.status_code < 400:
            return

        error_reason = f"HTTP {response.status_code}"
        try:
            payload = response.json()
            api_message = payload.get("error", {}).get("message")
            if api_message:
                error_reason = api_message
        except Exception:
            pass

        if response.status_code in (401, 403):
            raise StorageAuthenticationError(
                f"Google Sheets authorization failed during {operation_label}: {error_reason}. "
                "Please reconnect your Google account."
            )
        if response.status_code == 404:
            raise WorkbookNotConfiguredError(
                f"Google Spreadsheet not found during {operation_label}: {error_reason}. "
                "Verify the workbook still exists in your Google Drive."
            )
        if response.status_code == 429:
            raise StorageRateLimitError(
                f"Google Sheets API rate limit reached during {operation_label}. Please retry shortly."
            )

        raise CloudStorageError(
            f"Google Sheets API error during {operation_label}: {error_reason}"
        )

    async def check_drive_item_is_public(self, file_or_folder_id: str) -> bool:
        """
        Inspects Google Drive v3 `/permissions` for `file_or_folder_id`.
        Returns True if ANY permission has `type == "anyone"` (meaning the file
        or folder is publicly accessible via "Anyone with the link"), or False
        if access is Restricted to invited firm members/owner.
        """
        cleaned_id = (file_or_folder_id or "").strip()
        if not cleaned_id:
            return False

        try:
            async with self._create_http_client() as client:
                perm_res = await client.get(
                    f"{GOOGLE_DRIVE_FILES_API_URL}/{cleaned_id}/permissions",
                    params={"fields": "permissions(id,type,role)"},
                )
                if perm_res.status_code != 200:
                    return False
                permissions = perm_res.json().get("permissions", [])
                return any(
                    str(perm.get("type", "")).lower() == "anyone"
                    for perm in permissions
                )
        except Exception:
            return False

    async def _attach_sharing_security_audit(
        self, result: WorkbookInitializationResult
    ) -> WorkbookInitializationResult:
        """Audits both the linked Sheet and Drive Invoices folder for public link exposure."""
        sheet_public = await self.check_drive_item_is_public(result.workbook_id)
        folder_public = (
            await self.check_drive_item_is_public(result.invoices_folder_id)
            if result.invoices_folder_id
            else False
        )
        result.workbook_is_public = sheet_public
        result.invoices_folder_is_public = folder_public

        exposed_items: List[str] = []
        if sheet_public:
            exposed_items.append("Google Sheet")
        if folder_public:
            exposed_items.append("Google Drive Invoices folder")

        if exposed_items:
            joined = " and ".join(exposed_items)
            result.security_warning = (
                f"Security Warning: Your linked {joined} is currently shared with "
                "'Anyone with the link'. Change its Google Drive sharing setting to "
                "'Restricted' immediately so only invited firm members can access it."
            )
        else:
            result.security_warning = None

        return result

    async def initialize_firm_workbook(
        self, firm_name: str
    ) -> WorkbookInitializationResult:
        """
        Creates a new `<Firm Name> - Ledger` Google Sheet with `Clients` and
        `Transactions` tabs (or validates/repairs tabs on an existing `workbook_id`
        if one was explicitly supplied) and audits Drive sharing privacy.
        """
        if (self.connection_context.workbook_id or "").strip():
            result = await self.ensure_workbook_tabs_exist()
            folder_id = await self.ensure_invoices_folder_exists(firm_name or result.workbook_title)
            result.invoices_folder_id = folder_id
            result.invoices_folder_url = f"https://drive.google.com/drive/folders/{folder_id}"
            return await self._attach_sharing_security_audit(result)

        clean_firm_title = (firm_name or "Law Firm").strip() or "Law Firm"
        workbook_title = f"{clean_firm_title} - Ledger"

        create_payload: Dict[str, Any] = {
            "properties": {"title": workbook_title},
            "sheets": [
                {
                    "properties": {
                        "title": CLIENT_SHEET_TAB_NAME,
                        "gridProperties": {"frozenRowCount": 1},
                    }
                },
                {
                    "properties": {
                        "title": TRANSACTION_SHEET_TAB_NAME,
                        "gridProperties": {"frozenRowCount": 1},
                    }
                },
            ],
        }

        async with self._create_http_client() as client:
            create_res = await client.post(GOOGLE_SHEETS_API_BASE_URL, json=create_payload)
            self._raise_for_google_api_error(create_res, "create ledger spreadsheet")
            created_data = create_res.json()

            spreadsheet_id: str = created_data["spreadsheetId"]
            spreadsheet_url: str = created_data.get(
                "spreadsheetUrl",
                f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit",
            )
            self.connection_context.workbook_id = spreadsheet_id

            # Populate row-1 column headers on both newly created tabs
            headers_payload: Dict[str, Any] = {
                "valueInputOption": "RAW",
                "data": [
                    {
                        "range": f"{CLIENT_SHEET_TAB_NAME}!A1:G1",
                        "values": [CLIENT_SHEET_HEADERS],
                    },
                    {
                        "range": f"{TRANSACTION_SHEET_TAB_NAME}!A1:H1",
                        "values": [TRANSACTION_SHEET_HEADERS],
                    },
                ],
            }
            header_res = await client.post(
                f"{GOOGLE_SHEETS_API_BASE_URL}/{spreadsheet_id}/values:batchUpdate",
                json=headers_payload,
            )
            self._raise_for_google_api_error(header_res, "write initial column headers")

        invoices_folder_id = await self.ensure_invoices_folder_exists(clean_firm_title)

        init_result = WorkbookInitializationResult(
            workbook_id=spreadsheet_id,
            workbook_url=spreadsheet_url,
            workbook_title=workbook_title,
            invoices_folder_id=invoices_folder_id,
            invoices_folder_url=f"https://drive.google.com/drive/folders/{invoices_folder_id}",
        )
        return await self._attach_sharing_security_audit(init_result)

    async def ensure_workbook_tabs_exist(self) -> WorkbookInitializationResult:
        """
        Verifies an existing Google Sheet is reachable and ensures both `Clients`
        and `Transactions` tabs and their row-1 headers exist.
        """
        workbook_id = self.require_workbook_id()

        async with self._create_http_client() as client:
            meta_res = await client.get(
                f"{GOOGLE_SHEETS_API_BASE_URL}/{workbook_id}",
                params={
                    "fields": "spreadsheetId,spreadsheetUrl,properties.title,sheets.properties.title"
                },
            )
            self._raise_for_google_api_error(meta_res, "inspect workbook metadata")
            metadata = meta_res.json()

            existing_tab_titles = {
                sheet.get("properties", {}).get("title", "")
                for sheet in metadata.get("sheets", [])
            }

            missing_tab_requests: List[Dict[str, Any]] = []
            for required_tab in (CLIENT_SHEET_TAB_NAME, TRANSACTION_SHEET_TAB_NAME):
                if required_tab not in existing_tab_titles:
                    missing_tab_requests.append(
                        {
                            "addSheet": {
                                "properties": {
                                    "title": required_tab,
                                    "gridProperties": {"frozenRowCount": 1},
                                }
                            }
                        }
                    )

            if missing_tab_requests:
                add_tabs_res = await client.post(
                    f"{GOOGLE_SHEETS_API_BASE_URL}/{workbook_id}:batchUpdate",
                    json={"requests": missing_tab_requests},
                )
                self._raise_for_google_api_error(add_tabs_res, "create missing ledger tabs")

            # Check whether row 1 headers already exist; write them only if missing
            header_check_res = await client.get(
                f"{GOOGLE_SHEETS_API_BASE_URL}/{workbook_id}/values:batchGet",
                params=[
                    ("ranges", f"{CLIENT_SHEET_TAB_NAME}!A1:G1"),
                    ("ranges", f"{TRANSACTION_SHEET_TAB_NAME}!A1:H1"),
                ],
            )
            self._raise_for_google_api_error(header_check_res, "verify tab header rows")
            value_ranges = header_check_res.json().get("valueRanges", [])

            header_updates: List[Dict[str, Any]] = []
            clients_header_rows = value_ranges[0].get("values", []) if len(value_ranges) > 0 else []
            tx_header_rows = value_ranges[1].get("values", []) if len(value_ranges) > 1 else []

            if not clients_header_rows or not any(clients_header_rows[0]):
                header_updates.append(
                    {
                        "range": f"{CLIENT_SHEET_TAB_NAME}!A1:G1",
                        "values": [CLIENT_SHEET_HEADERS],
                    }
                )
            if not tx_header_rows or not any(tx_header_rows[0]):
                header_updates.append(
                    {
                        "range": f"{TRANSACTION_SHEET_TAB_NAME}!A1:H1",
                        "values": [TRANSACTION_SHEET_HEADERS],
                    }
                )

            if header_updates:
                write_headers_res = await client.post(
                    f"{GOOGLE_SHEETS_API_BASE_URL}/{workbook_id}/values:batchUpdate",
                    json={"valueInputOption": "RAW", "data": header_updates},
                )
                self._raise_for_google_api_error(write_headers_res, "populate missing headers")

            workbook_title = metadata.get("properties", {}).get("title", "Firm Ledger")
            workbook_url = metadata.get(
                "spreadsheetUrl",
                f"https://docs.google.com/spreadsheets/d/{workbook_id}/edit",
            )

        return WorkbookInitializationResult(
            workbook_id=workbook_id,
            workbook_url=workbook_url,
            workbook_title=workbook_title,
        )

    async def _fetch_indexed_tab_rows(
        self, tab_name: str, end_column_letter: str
    ) -> List[Tuple[int, List[Any]]]:
        """
        Fetches data rows starting at row 2 (`{tab_name}!A2:{end_column_letter}`)
        and pairs each row with its exact 1-based Google Sheets row number
        (`index + 2`) so targeted single-row updates hit the right row.
        """
        workbook_id = self.require_workbook_id()
        encoded_range = quote(f"{tab_name}!A2:{end_column_letter}", safe="!:")

        async with self._create_http_client() as client:
            res = await client.get(
                f"{GOOGLE_SHEETS_API_BASE_URL}/{workbook_id}/values/{encoded_range}",
                params={"valueRenderOption": "FORMATTED_VALUE"},
            )
            self._raise_for_google_api_error(res, f"read {tab_name} rows")
            raw_rows: List[List[Any]] = res.json().get("values", [])

        return [(zero_idx + 2, row) for zero_idx, row in enumerate(raw_rows)]

    async def _append_tab_row(
        self, tab_name: str, end_column_letter: str, row_values: List[Any]
    ) -> None:
        """Atomically appends a single row to the bottom of `tab_name`."""
        workbook_id = self.require_workbook_id()
        encoded_range = quote(f"{tab_name}!A:{end_column_letter}", safe="!:")

        async with self._create_http_client() as client:
            res = await client.post(
                f"{GOOGLE_SHEETS_API_BASE_URL}/{workbook_id}/values/{encoded_range}:append",
                params={
                    "valueInputOption": "USER_ENTERED",
                    "insertDataOption": "INSERT_ROWS",
                },
                json={"values": [row_values]},
            )
            self._raise_for_google_api_error(res, f"append row to {tab_name}")

    async def _overwrite_tab_row(
        self,
        tab_name: str,
        end_column_letter: str,
        sheet_row_number: int,
        row_values: List[Any],
    ) -> None:
        """Overwrites a single 1-based row (`A{row}:{end_col}{row}`) in place."""
        workbook_id = self.require_workbook_id()
        target_range = f"{tab_name}!A{sheet_row_number}:{end_column_letter}{sheet_row_number}"
        encoded_range = quote(target_range, safe="!:")

        async with self._create_http_client() as client:
            res = await client.put(
                f"{GOOGLE_SHEETS_API_BASE_URL}/{workbook_id}/values/{encoded_range}",
                params={"valueInputOption": "USER_ENTERED"},
                json={"values": [row_values]},
            )
            self._raise_for_google_api_error(res, f"update row {sheet_row_number} in {tab_name}")

    async def list_all_clients(self) -> List[ClientRecord]:
        """Returns all valid `ClientRecord` entries from `Clients!A2:G`."""
        indexed_rows = await self._fetch_indexed_tab_rows(
            CLIENT_SHEET_TAB_NAME, CLIENT_TAB_END_COLUMN
        )
        clients: List[ClientRecord] = []
        for _row_number, raw_row in indexed_rows:
            parsed_client = ClientRecord.from_sheet_row(raw_row)
            if parsed_client is not None:
                clients.append(parsed_client)
        return clients

    async def search_clients_for_prompt(
        self, prompt_text: str, max_results: int = 50
    ) -> List[ClientRecord]:
        """
        Matches clients mentioned in `prompt_text` — including partial or first-name
        matches when a surname is omitted (e.g., "Sanjay" matching "Sanjay Jeurkar") —
        then fills remaining slots up to `max_results` alphabetically so the AI can
        either auto-fill an exact match or ask the user to confirm partial matches.
        """
        all_clients = await self.list_all_clients()
        normalized_prompt = (prompt_text or "").strip().lower()
        prompt_word_tokens = {
            token for token in re.findall(r"[a-z0-9]+", normalized_prompt) if len(token) >= 3
        }

        prioritized_matches: List[ClientRecord] = []
        seen_names: set[str] = set()

        for client in all_clients:
            lowered_name = client.name.strip().lower()
            if not lowered_name:
                continue

            client_name_tokens = [
                token for token in re.findall(r"[a-z0-9]+", lowered_name) if len(token) >= 3
            ]
            has_full_substring_match = bool(normalized_prompt) and (
                lowered_name in normalized_prompt or normalized_prompt in lowered_name
            )
            has_partial_token_match = any(
                token in prompt_word_tokens for token in client_name_tokens
            )

            if has_full_substring_match or has_partial_token_match:
                if lowered_name not in seen_names:
                    prioritized_matches.append(client)
                    seen_names.add(lowered_name)

        # Fill remaining capacity with alphabetical directory entries (mirrors SQL UNION LIMIT 50)
        alphabetical_clients = sorted(all_clients, key=lambda c: c.name.lower())
        for client in alphabetical_clients:
            if len(prioritized_matches) >= max_results:
                break
            lowered_name = client.name.strip().lower()
            if lowered_name and lowered_name not in seen_names:
                prioritized_matches.append(client)
                seen_names.add(lowered_name)

        return prioritized_matches

    async def upsert_client_record(self, client_record: ClientRecord) -> bool:
        """
        Inserts a new client if no case-insensitive name match exists.
        If the client already exists without an email and `client_record.email`
        is provided, backfills the email on the existing row.
        """
        target_name_lower = client_record.name.strip().lower()
        indexed_rows = await self._fetch_indexed_tab_rows(
            CLIENT_SHEET_TAB_NAME, CLIENT_TAB_END_COLUMN
        )

        for sheet_row_number, raw_row in indexed_rows:
            existing_client = ClientRecord.from_sheet_row(raw_row)
            if existing_client and existing_client.name.strip().lower() == target_name_lower:
                if not existing_client.email and client_record.email:
                    existing_client.email = client_record.email
                    existing_client.updated_at = current_utc_iso_timestamp()
                    await self._overwrite_tab_row(
                        CLIENT_SHEET_TAB_NAME,
                        CLIENT_TAB_END_COLUMN,
                        sheet_row_number,
                        existing_client.to_sheet_row(),
                    )
                return False

        await self._append_tab_row(
            CLIENT_SHEET_TAB_NAME, CLIENT_TAB_END_COLUMN, client_record.to_sheet_row()
        )
        return True

    async def update_existing_client(
        self,
        client_name: str,
        address_line1: str = "",
        address_line2: str = "",
        address_line3: str = "",
        new_email: Optional[str] = None,
        new_name: Optional[str] = None,
    ) -> bool:
        """Updates an existing client's name, address, and/or email by case-insensitive name."""
        target_name_lower = client_name.strip().lower()
        indexed_rows = await self._fetch_indexed_tab_rows(
            CLIENT_SHEET_TAB_NAME, CLIENT_TAB_END_COLUMN
        )

        for sheet_row_number, raw_row in indexed_rows:
            existing_client = ClientRecord.from_sheet_row(raw_row)
            if existing_client and existing_client.name.strip().lower() == target_name_lower:
                if new_name and new_name.strip():
                    existing_client.name = new_name.strip()
                if any((address_line1.strip(), address_line2.strip(), address_line3.strip())):
                    existing_client.address_line1 = address_line1.strip()
                    existing_client.address_line2 = address_line2.strip()
                    existing_client.address_line3 = address_line3.strip()
                if new_email:
                    existing_client.email = new_email
                existing_client.updated_at = current_utc_iso_timestamp()

                await self._overwrite_tab_row(
                    CLIENT_SHEET_TAB_NAME,
                    CLIENT_TAB_END_COLUMN,
                    sheet_row_number,
                    existing_client.to_sheet_row(),
                )
                return True

        return False

    async def get_client_email_by_name(self, client_name: str) -> Optional[str]:
        """Looks up a client's email address by case-insensitive name match."""
        target_name_lower = (client_name or "").strip().lower()
        if not target_name_lower:
            return None

        for client in await self.list_all_clients():
            if client.name.strip().lower() == target_name_lower and client.email:
                return client.email
        return None

    async def upsert_financial_transaction(
        self, transaction_record: TransactionRecord
    ) -> None:
        """
        Upserts an `EARNING` or `EXPENSE` row in `Transactions!A2:H` matched by
        `invoice_id`. Overwrites the matching row if found; appends otherwise.
        """
        target_invoice_lower = transaction_record.invoice_id.strip().lower()
        indexed_rows = await self._fetch_indexed_tab_rows(
            TRANSACTION_SHEET_TAB_NAME, TRANSACTION_TAB_END_COLUMN
        )

        for sheet_row_number, raw_row in indexed_rows:
            existing_tx = TransactionRecord.from_sheet_row(raw_row)
            if (
                existing_tx
                and existing_tx.invoice_id.strip().lower() == target_invoice_lower
            ):
                transaction_record.created_at = current_utc_iso_timestamp()
                await self._overwrite_tab_row(
                    TRANSACTION_SHEET_TAB_NAME,
                    TRANSACTION_TAB_END_COLUMN,
                    sheet_row_number,
                    transaction_record.to_sheet_row(),
                )
                return

        await self._append_tab_row(
            TRANSACTION_SHEET_TAB_NAME,
            TRANSACTION_TAB_END_COLUMN,
            transaction_record.to_sheet_row(),
        )

    async def get_transaction_by_invoice_id(
        self,
        invoice_id: str,
        expected_type: Optional[TransactionType] = None,
    ) -> Optional[TransactionRecord]:
        """Looks up a single transaction by `invoice_id` (and optional type filter)."""
        target_invoice_lower = (invoice_id or "").strip().lower()
        if not target_invoice_lower:
            return None

        for tx in await self.list_all_transactions():
            if tx.invoice_id.strip().lower() == target_invoice_lower:
                if expected_type is None or tx.transaction_type == expected_type:
                    return tx
        return None

    async def list_all_transactions(self) -> List[TransactionRecord]:
        """Returns all valid `TransactionRecord` entries from `Transactions!A2:H`."""
        indexed_rows = await self._fetch_indexed_tab_rows(
            TRANSACTION_SHEET_TAB_NAME, TRANSACTION_TAB_END_COLUMN
        )
        transactions: List[TransactionRecord] = []
        for _row_number, raw_row in indexed_rows:
            parsed_tx = TransactionRecord.from_sheet_row(raw_row)
            if parsed_tx is not None:
                transactions.append(parsed_tx)
        return transactions

    # -----------------------------------------------------------------------
    # Google Drive v3 Nested Folder Tree, Upload, Existing-File Linking & Download
    # -----------------------------------------------------------------------

    async def _find_or_create_drive_folder(
        self,
        http_client: httpx.AsyncClient,
        folder_name: str,
        parent_folder_id: Optional[str] = None,
    ) -> str:
        """
        Finds an existing non-trashed Google Drive folder named `folder_name`
        inside `parent_folder_id` (or anywhere at top level if `parent_folder_id`
        is None) and reuses it; creates the folder only if it does not exist yet.
        """
        escaped_title = _escape_drive_query_literal(folder_name)
        query_clauses = [
            "mimeType = 'application/vnd.google-apps.folder'",
            f"name = '{escaped_title}'",
            "trashed = false",
        ]
        if parent_folder_id:
            escaped_parent = _escape_drive_query_literal(parent_folder_id)
            query_clauses.insert(0, f"'{escaped_parent}' in parents")

        search_res = await http_client.get(
            GOOGLE_DRIVE_FILES_API_URL,
            params={
                "q": " and ".join(query_clauses),
                "fields": "files(id,name)",
                "pageSize": 1,
            },
        )
        self._raise_for_google_api_error(search_res, f"search Drive folder '{folder_name}'")
        matched_folders = search_res.json().get("files", [])
        if matched_folders:
            return str(matched_folders[0]["id"])

        create_body: Dict[str, Any] = {
            "name": folder_name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent_folder_id:
            create_body["parents"] = [parent_folder_id]

        create_res = await http_client.post(
            GOOGLE_DRIVE_FILES_API_URL,
            params={"fields": "id,name"},
            json=create_body,
        )
        self._raise_for_google_api_error(create_res, f"create Drive folder '{folder_name}'")
        return str(create_res.json()["id"])

    async def ensure_invoices_folder_exists(self, firm_name: str) -> str:
        """
        Ensures the firm's `<Firm Name> - Invoices` folder exists in Google Drive.
        - If `invoices_folder_id` points directly to `<Firm Name> - Invoices`, reuses it.
        - If `invoices_folder_id` points to a parent workspace folder pasted by the
          firm admin, finds or creates `<Firm Name> - Invoices` inside that parent folder.
        - Otherwise finds or creates `<Firm Name> - Invoices` at Drive root.
        """
        existing_folder_id = extract_google_drive_folder_id(
            self.connection_context.invoices_folder_id
        )
        clean_firm = _normalize_drive_folder_name(firm_name, fallback="Law Firm")
        root_folder_title = f"{clean_firm} - Invoices"

        async with self._create_http_client() as client:
            parent_container_id: Optional[str] = None
            if existing_folder_id:
                check_res = await client.get(
                    f"{GOOGLE_DRIVE_FILES_API_URL}/{existing_folder_id}",
                    params={"fields": "id,name,trashed"},
                )
                if check_res.status_code == 200:
                    folder_meta = check_res.json()
                    if not folder_meta.get("trashed", False):
                        existing_name = (folder_meta.get("name") or "").strip()
                        if existing_name.lower() == root_folder_title.lower():
                            self.connection_context.invoices_folder_id = existing_folder_id
                            return existing_folder_id
                        # Treat the pasted folder as the workspace container holding `<Firm> - Invoices`
                        parent_container_id = existing_folder_id

            resolved_root_id = await self._find_or_create_drive_folder(
                http_client=client,
                folder_name=root_folder_title,
                parent_folder_id=parent_container_id,
            )
            self.connection_context.invoices_folder_id = resolved_root_id
            return resolved_root_id

    async def find_existing_invoice_pdf_in_drive(
        self, invoice_id: str
    ) -> Optional[DrivePdfFileResult]:
        """
        Searches the firm's Google Drive (across all `<User Name>/<Client Name>/`
        subfolders) for an already-stored non-trashed PDF matching `invoice_id`.
        """
        cleaned_invoice_id = (invoice_id or "").strip()
        if not cleaned_invoice_id:
            return None

        escaped_id = _escape_drive_query_literal(cleaned_invoice_id)
        drive_query = (
            f"mimeType = 'application/pdf' and name contains '{escaped_id}' and trashed = false"
        )

        async with self._create_http_client() as client:
            res = await client.get(
                GOOGLE_DRIVE_FILES_API_URL,
                params={
                    "q": drive_query,
                    "orderBy": "modifiedTime desc",
                    "fields": "files(id,name,webViewLink)",
                    "pageSize": 1,
                },
            )
            self._raise_for_google_api_error(res, "search existing invoice PDF in Google Drive")
            files = res.json().get("files", [])
            if files:
                found = files[0]
                fid: str = found["id"]
                return DrivePdfFileResult(
                    file_id=fid,
                    file_name=found.get("name", f"{cleaned_invoice_id}.pdf"),
                    web_view_link=found.get("webViewLink")
                    or f"https://drive.google.com/file/d/{fid}/view",
                )

        return None

    async def upload_invoice_pdf_to_drive(
        self,
        local_pdf_path: str,
        pdf_filename: str,
        firm_name: str = "Law Firm",
        user_name: str = "User",
        client_name: str = "Client",
    ) -> DrivePdfFileResult:
        """
        Uploads `local_pdf_path` into the nested Google Drive folder structure:
            `<Firm Name> - Invoices / <User Name> / <Client Name> / <pdf_filename>`

        Reuses existing folders at every level (`Firm -> User -> Client`) and
        updates the PDF in place if `pdf_filename` already exists inside `<Client Name>/`.
        """
        if not os.path.exists(local_pdf_path):
            raise CloudStorageError("Generated PDF file was not found on local disk for Drive upload.")

        with open(local_pdf_path, "rb") as pdf_file:
            pdf_bytes = pdf_file.read()

        # 1. Resolve Level 1: `<Firm Name> - Invoices`
        firm_root_folder_id = await self.ensure_invoices_folder_exists(firm_name)
        clean_user_folder = _normalize_drive_folder_name(user_name, fallback="User")
        clean_client_folder = _normalize_drive_folder_name(client_name, fallback="Client")
        escaped_filename = _escape_drive_query_literal(pdf_filename)

        async with self._create_http_client() as client:
            # 2. Resolve Level 2: `<Firm Name> - Invoices / <User Name>`
            user_folder_id = await self._find_or_create_drive_folder(
                http_client=client,
                folder_name=clean_user_folder,
                parent_folder_id=firm_root_folder_id,
            )

            # 3. Resolve Level 3: `<Firm Name> - Invoices / <User Name> / <Client Name>`
            client_folder_id = await self._find_or_create_drive_folder(
                http_client=client,
                folder_name=clean_client_folder,
                parent_folder_id=user_folder_id,
            )

            # 4. Check if `pdf_filename` already exists inside `<Client Name>/`
            escaped_client_folder = _escape_drive_query_literal(client_folder_id)
            existing_query = (
                f"'{escaped_client_folder}' in parents and mimeType = 'application/pdf' "
                f"and name = '{escaped_filename}' and trashed = false"
            )
            check_res = await client.get(
                GOOGLE_DRIVE_FILES_API_URL,
                params={"q": existing_query, "fields": "files(id,name,webViewLink)", "pageSize": 1},
            )
            self._raise_for_google_api_error(check_res, "check existing invoice PDF in client folder")
            existing_files = check_res.json().get("files", [])

            if existing_files:
                existing_id: str = existing_files[0]["id"]
                update_res = await client.patch(
                    f"{GOOGLE_DRIVE_UPLOAD_API_URL}/{existing_id}",
                    params={"uploadType": "media", "fields": "id,name,webViewLink"},
                    headers={
                        "Authorization": f"Bearer {self.connection_context.access_token}",
                        "Content-Type": "application/pdf",
                    },
                    content=pdf_bytes,
                )
                self._raise_for_google_api_error(update_res, "update invoice PDF in Google Drive")
                updated_meta = update_res.json()
                file_id = updated_meta["id"]
                return DrivePdfFileResult(
                    file_id=file_id,
                    file_name=updated_meta.get("name", pdf_filename),
                    web_view_link=updated_meta.get("webViewLink")
                    or f"https://drive.google.com/file/d/{file_id}/view",
                )

            # 5. Upload new PDF inside `<Client Name>/`
            boundary = f"ledger_pdf_{uuid.uuid4().hex}"
            metadata_json = json.dumps(
                {
                    "name": pdf_filename,
                    "mimeType": "application/pdf",
                    "parents": [client_folder_id],
                }
            ).encode("utf-8")

            multipart_body = (
                f"--{boundary}\r\n"
                "Content-Type: application/json; charset=UTF-8\r\n\r\n"
            ).encode("utf-8") + metadata_json + (
                f"\r\n--{boundary}\r\n"
                "Content-Type: application/pdf\r\n\r\n"
            ).encode("utf-8") + pdf_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

            upload_res = await client.post(
                GOOGLE_DRIVE_UPLOAD_API_URL,
                params={"uploadType": "multipart", "fields": "id,name,webViewLink"},
                headers={
                    "Authorization": f"Bearer {self.connection_context.access_token}",
                    "Content-Type": f"multipart/related; boundary={boundary}",
                },
                content=multipart_body,
            )
            self._raise_for_google_api_error(upload_res, "upload invoice PDF to Google Drive")
            created_meta = upload_res.json()
            created_id: str = created_meta["id"]

        return DrivePdfFileResult(
            file_id=created_id,
            file_name=created_meta.get("name", pdf_filename),
            web_view_link=created_meta.get("webViewLink")
            or f"https://drive.google.com/file/d/{created_id}/view",
        )

    async def download_invoice_pdf_from_drive(
        self,
        file_reference_or_url: str,
        destination_local_path: str,
        invoice_id_fallback: Optional[str] = None,
    ) -> str:
        """
        Downloads an invoice PDF from the firm's Google Drive to `destination_local_path`.
        Accepts a full Google Drive link (`https://drive.google.com/file/d/<ID>/view`),
        a raw Drive file ID, or automatically searches Drive by `invoice_id_fallback`
        if the sheet row only had a bare filename or empty reference.
        """
        resolved_file_id = extract_google_drive_file_id(file_reference_or_url)

        if not resolved_file_id and invoice_id_fallback:
            discovered = await self.find_existing_invoice_pdf_in_drive(invoice_id_fallback)
            if discovered is not None:
                resolved_file_id = discovered.file_id

        if not resolved_file_id:
            raise CloudStorageError(
                "Could not locate a Google Drive PDF link or matching Drive file for this invoice."
            )

        async with self._create_http_client() as client:
            download_res = await client.get(
                f"{GOOGLE_DRIVE_FILES_API_URL}/{resolved_file_id}",
                params={"alt": "media"},
            )
            self._raise_for_google_api_error(download_res, "download invoice PDF from Google Drive")

        with open(destination_local_path, "wb") as output_file:
            output_file.write(download_res.content)

        return destination_local_path
