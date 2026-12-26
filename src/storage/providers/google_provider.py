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
import re
from urllib.parse import quote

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
    StorageConnectionContext,
    TransactionRecord,
    TransactionType,
    WorkbookInitializationResult,
    current_utc_iso_timestamp,
)

GOOGLE_SHEETS_API_BASE_URL = "https://sheets.googleapis.com/v4/spreadsheets"
DEFAULT_HTTP_TIMEOUT_SECONDS = 20.0

# Ending spreadsheet column letters matching our header counts:
# - `Clients` tab has 7 columns (client_id .. updated_at) -> Columns A through G
# - `Transactions` tab has 8 columns (invoice_id .. created_at) -> Columns A through H
CLIENT_TAB_END_COLUMN = "G"
TRANSACTION_TAB_END_COLUMN = "H"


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

    async def initialize_firm_workbook(
        self, firm_name: str
    ) -> WorkbookInitializationResult:
        """
        Creates a new `<Firm Name> - Ledger` Google Sheet with `Clients` and
        `Transactions` tabs (or validates/repairs tabs on an existing `workbook_id`
        if one was explicitly supplied).
        """
        if (self.connection_context.workbook_id or "").strip():
            return await self.ensure_workbook_tabs_exist()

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

        return WorkbookInitializationResult(
            workbook_id=spreadsheet_id,
            workbook_url=spreadsheet_url,
            workbook_title=workbook_title,
        )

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
                params={"valueRenderOption": "FORMATTED_STRING"},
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
        address_line1: str,
        address_line2: str = "",
        address_line3: str = "",
        new_email: Optional[str] = None,
    ) -> bool:
        """Updates an existing client's address (and optional email) by case-insensitive name."""
        target_name_lower = client_name.strip().lower()
        indexed_rows = await self._fetch_indexed_tab_rows(
            CLIENT_SHEET_TAB_NAME, CLIENT_TAB_END_COLUMN
        )

        for sheet_row_number, raw_row in indexed_rows:
            existing_client = ClientRecord.from_sheet_row(raw_row)
            if existing_client and existing_client.name.strip().lower() == target_name_lower:
                existing_client.address_line1 = address_line1 or ""
                existing_client.address_line2 = address_line2 or ""
                existing_client.address_line3 = address_line3 or ""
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
