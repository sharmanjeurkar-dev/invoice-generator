"""
Ledger FastAPI Backend Microservice.

Architecture Split:
    - Supabase PostgreSQL (`DB_URL`): Used ONLY for user/team management
      (`public.profiles`), firm branding/bank details, invoice/expense sequence
      counters, and non-secret spreadsheet pointers (`public.firm_settings`).
    - Firm Cloud Spreadsheet (`BaseFirmStorageProvider`, currently Google Sheets):
      Stores 100% of confidential client directories (`Clients` tab) and
      financial ledger entries (`Transactions` tab) using the lawyer's
      per-request OAuth access token (`X-Storage-Token` header).

Zero-PII Logging Policy:
    Client names, addresses, email addresses, OAuth tokens, and financial
    amounts are never printed to stdout/CloudWatch logs.
"""

import asyncio
import base64
import json
import os
import re
import sys
import uuid
from typing import Any, Dict, List, Optional, Tuple

import anyio
import asyncpg
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from mangum import Mangum
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel
from starlette.background import BackgroundTask

# Ensure both repository root and `src/` are importable in local dev and AWS Lambda
current_script_dir = os.path.dirname(os.path.abspath(__file__))
src_root_dir = os.path.abspath(os.path.join(current_script_dir, ".."))
repo_root_dir = os.path.abspath(os.path.join(current_script_dir, "..", ".."))
for candidate_path in (repo_root_dir, src_root_dir):
    if candidate_path not in sys.path:
        sys.path.insert(0, candidate_path)

from src.document.invoice_storage import (
    download_invoice_pdf_from_firm_drive,
    find_existing_drive_invoice_pdf,
    save_invoice_pdf_to_firm_drive,
)
from src.document.Pdf_generator import generate_invoice_pdf
from src.intelligence.llm.llma_service import generate_json_for_invoice_from_prompt
from src.intelligence.tools.onboarding_receipt_email import (
    send_user_approval_receipt_email,
)
from src.storage.providers.analytics import build_financial_analysis_summary
from src.storage.providers.base import (
    BaseFirmStorageProvider,
    CloudStorageError,
    StorageAuthenticationError,
    StorageRateLimitError,
    WorkbookNotConfiguredError,
)
from src.storage.providers.factory import create_firm_storage_provider
from src.storage.providers.google_provider import (
    extract_google_drive_file_id,
    extract_google_drive_folder_id,
    extract_google_spreadsheet_id,
)
from src.storage.providers.models import (
    ClientRecord,
    StorageConnectionContext,
    SupportedStorageProvider,
    TransactionRecord,
)

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")
PDF_RENDER_SEMAPHORE = asyncio.Semaphore(3)

# Generic corporate/legal words excluded when checking for partial first-name matches
_COMMON_NAME_STOPWORDS = {
    "legal",
    "law",
    "firm",
    "india",
    "pvt",
    "ltd",
    "llp",
    "inc",
    "corp",
    "company",
    "services",
    "associates",
    "partners",
    "solutions",
    "enterprises",
    "group",
    "the",
    "and",
    "for",
    "bill",
    "invoice",
    "draft",
    "client",
}

# Affirmative words indicating the user confirmed an inferred client update in chat
_CONFIRMATION_WORDS = {"yes", "yep", "yeah", "save", "confirm", "confirmed", "sure", "ok", "okay", "proceed"}

# Words indicating the user is requesting a tweak/edit rather than finalizing the save
_EDIT_OR_NEGATION_WORDS = {
    "no",
    "not",
    "wait",
    "but",
    "except",
    "instead",
    "change",
    "edit",
    "modify",
    "update",
    "fix",
    "actually",
    "wrong",
    "make",
    "replace",
    "add",
    "remove",
}


# ---------------------------------------------------------------------------
# Request & Domain Payload Schemas
# ---------------------------------------------------------------------------


class AddressModel(BaseModel):
    line1: str
    line2: Optional[str] = None
    line3: Optional[str] = None


class ClientModel(BaseModel):
    name: str
    address: AddressModel
    email: Optional[str] = None


class ServiceModel(BaseModel):
    category: str = "Legal Professional Fees"
    details: str
    qty: int = 1
    amount: float


class InvoicePayloadModel(BaseModel):
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    client: ClientModel
    services: List[ServiceModel]
    subtotal: float
    gst: Optional[float] = 0
    total: float


class PromptRequestModel(BaseModel):
    prompt: str
    user_id: str
    user_name: Optional[str] = "User"


class FirmSettingsModel(BaseModel):
    firm_name: str
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    email_sender: Optional[str] = None
    bank_name: Optional[str] = None
    account_number: Optional[str] = None
    ifsc_code: Optional[str] = None
    logo_url: Optional[str] = None
    pan_number: Optional[str] = None
    contact_number: Optional[str] = None
    contact_email: Optional[str] = None
    bank_branch: Optional[str] = None
    storage_provider: Optional[str] = None
    workbook_id: Optional[str] = None
    invoices_folder_id: Optional[str] = None


class InitializeStorageRequestModel(BaseModel):
    provider: SupportedStorageProvider = "google"
    existing_workbook_id: Optional[str] = None
    existing_invoices_folder_id: Optional[str] = None
    firm_name: Optional[str] = None


class ConfirmClientSaveRequestModel(BaseModel):
    name: str
    address_line1: str
    address_line2: Optional[str] = ""
    address_line3: Optional[str] = ""
    email: Optional[str] = None
    overwrite_existing: bool = False


class UserEmailConfigModel(BaseModel):
    outbound_email: str
    app_password: Optional[str] = None


# ---------------------------------------------------------------------------
# FastAPI App & CORS Setup
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Ledger",
    description="Zero-DB cloud-spreadsheet microservice for legal billing and reporting",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
        "https://ledgerai-smoky.vercel.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-Email-Status",
        "X-Pending-Client-Save",
        "X-Drive-Invoice-Url",
        "Content-Disposition",
    ],
)

handler = Mangum(app=app)


# ---------------------------------------------------------------------------
# Internal Helpers (Supabase Connection, Prefix Formatting, Prompt Rules)
# ---------------------------------------------------------------------------


async def open_supabase_connection() -> asyncpg.Connection:
    """
    Opens a Supabase PostgreSQL connection with `statement_cache_size=0` so
    PgBouncer transaction pooling (port 6543) never raises prepared-statement errors.
    """
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL environment variable is not configured.")
    return await asyncpg.connect(DATABASE_URL, statement_cache_size=0)


def sanitize_filename_segment(raw_label: str, fallback: str) -> str:
    """Converts a full firm or client name into a clean, filesystem-safe filename segment."""
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]", "_", (raw_label or "").strip())
    collapsed = re.sub(r"_+", "_", cleaned).strip("_")
    return collapsed or fallback


async def fetch_firm_settings_row(firm_id: str) -> Dict[str, Any]:
    """Fetches non-sensitive firm metadata from Supabase `public.firm_settings`."""
    connection = await open_supabase_connection()
    try:
        record = await connection.fetchrow(
            "SELECT * FROM public.firm_settings WHERE id = $1::uuid",
            firm_id,
        )
        return dict(record) if record else {}
    finally:
        await connection.close()


async def fetch_user_email_credentials(user_id: Optional[str]) -> Tuple[str, str]:
    """
    Fetches the individual lawyer's `(outbound_email, email_app_password)` from
    `public.profiles`. Returns `("", "")` if not configured yet.
    """
    if not user_id:
        return "", ""
    connection = await open_supabase_connection()
    try:
        row = await connection.fetchrow(
            """
            SELECT outbound_email, email_app_password
            FROM public.profiles
            WHERE id = $1::uuid;
            """,
            user_id,
        )
        if not row:
            return "", ""
        sender = (row["outbound_email"] or "").strip()
        password = (row["email_app_password"] or "").strip()
        return sender, password
    except Exception:
        return "", ""
    finally:
        await connection.close()


def resolve_storage_provider_for_request(
    firm_settings: Dict[str, Any],
    header_access_token: Optional[str],
    header_provider: Optional[str],
) -> BaseFirmStorageProvider:
    """
    Builds a per-request `BaseFirmStorageProvider` from the lawyer's short-lived
    `X-Storage-Token` HTTP header and the firm's saved `workbook_id`.
    """
    configured_provider = (
        header_provider
        or firm_settings.get("storage_provider")
        or "google"
    ).strip().lower()

    if configured_provider != "google":
        raise CloudStorageError(
            f"Only Google Sheets ('google') is enabled right now (got '{configured_provider}')."
        )

    context = StorageConnectionContext(
        provider="google",
        access_token=(header_access_token or "").strip(),
        workbook_id=firm_settings.get("workbook_id"),
        invoices_folder_id=firm_settings.get("invoices_folder_id"),
    )
    return create_firm_storage_provider(context)


def translate_storage_error_to_json_response(error: CloudStorageError) -> JSONResponse:
    """Maps typed cloud-storage errors into structured HTTP responses for the UI."""
    if isinstance(error, StorageAuthenticationError):
        return JSONResponse(
            status_code=401,
            content={
                "status": "error",
                "code": "STORAGE_AUTH_REQUIRED",
                "detail": str(error),
                "message": str(error),
            },
        )
    if isinstance(error, WorkbookNotConfiguredError):
        return JSONResponse(
            status_code=428,
            content={
                "status": "error",
                "code": "WORKBOOK_NOT_CONFIGURED",
                "detail": str(error),
                "message": str(error),
            },
        )
    if isinstance(error, StorageRateLimitError):
        return JSONResponse(
            status_code=429,
            content={
                "status": "error",
                "code": "STORAGE_RATE_LIMITED",
                "detail": str(error),
                "message": str(error),
            },
        )
    return JSONResponse(
        status_code=502,
        content={
            "status": "error",
            "code": "STORAGE_PROVIDER_ERROR",
            "detail": str(error),
            "message": str(error),
        },
    )


def strip_system_notes_from_prompt(raw_prompt: str) -> str:
    """Removes trailing `[SYSTEM NOTE: ...]` metadata blocks when inspecting user text."""
    return raw_prompt.split("[SYSTEM NOTE:")[0].strip()


def extract_latest_user_reply(raw_prompt: str) -> str:
    """Extracts the user's most recent message turn from multi-turn prompt text."""
    conversational_body = strip_system_notes_from_prompt(raw_prompt)
    marker = "User answered:"
    if marker in conversational_body:
        return conversational_body.rsplit(marker, 1)[-1].strip()
    return conversational_body


def find_partial_only_client_matches(
    raw_prompt: str, candidate_clients: List[ClientRecord]
) -> List[str]:
    """
    Detects when the user typed a partial/first name without a surname (e.g.,
    "Sanjay") that partially matches one or more multi-word clients in the sheet
    (e.g., "Sanjay Jeurkar", "Sanjay Mehta"), while NO full client name was
    explicitly stated anywhere in the conversation.
    """
    cleaned_conversation = strip_system_notes_from_prompt(raw_prompt).lower()
    if not cleaned_conversation:
        return []

    # If ANY saved client's full name already appears verbatim in the conversation,
    # the lawyer has already disambiguated who they mean.
    for client in candidate_clients:
        full_name_lower = client.name.strip().lower()
        if full_name_lower and full_name_lower in cleaned_conversation:
            return []

    prompt_tokens = {
        tok
        for tok in re.findall(r"[a-z0-9]+", cleaned_conversation)
        if len(tok) >= 3 and tok not in _COMMON_NAME_STOPWORDS
    }

    ambiguous_client_names: List[str] = []
    for client in candidate_clients:
        client_words = [
            tok
            for tok in re.findall(r"[a-z0-9]+", client.name.lower())
            if len(tok) >= 3 and tok not in _COMMON_NAME_STOPWORDS
        ]
        # Only flag multi-word names where at least one name token matched,
        # meaning a surname or company suffix was omitted by the user.
        if len(client_words) >= 2 and any(word in prompt_tokens for word in client_words):
            ambiguous_client_names.append(client.name.strip())

    return ambiguous_client_names


def build_client_directory_prompt_context(
    raw_prompt: str, matched_clients: List[ClientRecord]
) -> str:
    """
    Formats known clients from Google Sheets into `<database_context>` for the
    LLM and injects a disambiguation rule whenever only a partial/first name was given.
    """
    if not matched_clients:
        return ""

    directory_lines: List[str] = []
    for client in matched_clients:
        full_address = ", ".join(
            part.strip()
            for part in (client.address_line1, client.address_line2, client.address_line3)
            if part and part.strip()
        )
        email_suffix = f" | Email: {client.email}" if client.email else ""
        if full_address:
            directory_lines.append(f"- {client.name}: {full_address}{email_suffix}")

    if not directory_lines:
        return ""

    context_block = (
        "\n\n<database_context>\n"
        "KNOWN CLIENT DIRECTORY:\n"
        + "\n".join(directory_lines)
        + "\n</database_context>\n"
        "SYSTEM RULE: If the user specifies an exact client from <database_context>, "
        "extract their exact saved address for the JSON."
    )

    partial_candidates = find_partial_only_client_matches(raw_prompt, matched_clients)
    if partial_candidates:
        options_str = ", ".join(f"'{name}'" for name in partial_candidates[:10])
        context_block += (
            "\n\n<partial_client_name_rule>\n"
            f"IMPORTANT: The user mentioned a partial name (missing surname or full title) "
            f"that partially matches existing directory client(s): [{options_str}]. "
            "If the user is trying to draft an invoice or update a client and has NOT "
            "explicitly provided a brand-new full address for a new person, YOU MUST NOT "
            "guess! Output a clarification JSON asking whether they mean one of these "
            f"existing clients ({options_str}) or a different/new client.\n"
            "</partial_client_name_rule>"
        )

    return context_block


def determine_pending_client_save_payload(
    existing_clients: List[ClientRecord],
    drafted_name: str,
    line1: str,
    line2: str,
    line3: str,
    drafted_email: Optional[str],
) -> Optional[Dict[str, Any]]:
    """
    Checks whether the client details inferred during `draft_invoice` are either
    brand-new (not yet in the firm's `Clients` sheet) or contain newly inferred
    contact fields so the UI can ask the user before saving to Google Sheets.
    """
    normalized_target = (drafted_name or "").strip().lower()
    if not normalized_target or not line1.strip():
        return None

    matched_existing: Optional[ClientRecord] = None
    for client in existing_clients:
        if client.name.strip().lower() == normalized_target:
            matched_existing = client
            break

    if matched_existing is None:
        return {
            "is_new_client": True,
            "name": drafted_name.strip(),
            "address_line1": line1.strip(),
            "address_line2": line2.strip(),
            "address_line3": line3.strip(),
            "email": (drafted_email or "").strip() or None,
        }

    # Check if a new email or updated address was inferred during this discussion
    existing_addr_tuple = (
        matched_existing.address_line1.strip().lower(),
        matched_existing.address_line2.strip().lower(),
        matched_existing.address_line3.strip().lower(),
    )
    drafted_addr_tuple = (
        line1.strip().lower(),
        line2.strip().lower(),
        line3.strip().lower(),
    )
    has_new_email = bool(drafted_email and drafted_email.strip()) and (
        (matched_existing.email or "").strip().lower() != drafted_email.strip().lower()
    )
    has_different_address = existing_addr_tuple != drafted_addr_tuple

    if has_new_email or has_different_address:
        changes = []
        if has_different_address:
            old_addr = ", ".join(
                p
                for p in (
                    matched_existing.address_line1.strip(),
                    matched_existing.address_line2.strip(),
                    matched_existing.address_line3.strip(),
                )
                if p
            ) or "(empty)"
            new_addr = ", ".join(
                p for p in (line1.strip(), line2.strip(), line3.strip()) if p
            ) or "(empty)"
            changes.append({"field": "Address", "old": old_addr, "new": new_addr})
        if has_new_email:
            changes.append(
                {
                    "field": "Email",
                    "old": (matched_existing.email or "").strip() or "(empty)",
                    "new": (drafted_email or "").strip(),
                }
            )
        return {
            "is_new_client": False,
            "name": matched_existing.name,
            "address_line1": line1.strip(),
            "address_line2": line2.strip(),
            "address_line3": line3.strip(),
            "email": (drafted_email or "").strip() or matched_existing.email,
            "changes": changes,
        }

    return None


def build_client_update_preview_message(
    client_name: str,
    line1: str,
    line2: str,
    line3: str,
    new_email: Optional[str],
    new_name: Optional[str] = None,
) -> str:
    """Builds the deterministic preview message shown before overwriting a client row."""
    lines = []
    if new_name and new_name.strip() and new_name.strip().lower() != client_name.strip().lower():
        lines.append(f"• Name: {client_name} → {new_name.strip()}")
    formatted_addr = ", ".join(part for part in (line1, line2, line3) if part)
    if formatted_addr:
        lines.append(f"• Address: {formatted_addr}")
    if new_email:
        lines.append(f"• Email: {new_email}")
    if not lines:
        lines.append("• (No changes detected)")
    changes_block = "\n".join(lines)
    return (
        f"From our discussion, I inferred these updates for {client_name}:\n"
        f"{changes_block}\n\n"
        "Should I save these updated details to your Clients sheet? "
        "(Reply 'Yes' to confirm, or tell me any changes)"
    )


def user_confirmed_client_update_in_chat(
    raw_prompt: str,
    client_name: str,
    line1: str,
    line2: str,
    line3: str,
    new_email: Optional[str],
    new_name: Optional[str] = None,
) -> bool:
    """
    Returns True ONLY when:
      1. The immediately preceding AI message displayed the exact same preview
         for `(client_name, line1, line2, line3, new_email, new_name)` (meaning
         the user did not tweak any field in their latest turn), AND
      2. The user's latest reply contains an affirmative confirmation word and
         no modification/negation words (like "Ok wait, change floor to 5").
    """
    cleaned_prompt = strip_system_notes_from_prompt(raw_prompt)
    expected_preview = build_client_update_preview_message(
        client_name, line1, line2, line3, new_email, new_name
    )

    # Check the most recent `AI asked:` turn so stale confirmations never misfire
    if "AI asked:" not in cleaned_prompt:
        return False
    last_ai_segment = cleaned_prompt.rsplit("AI asked:", 1)[-1]
    last_ai_message = last_ai_segment.split("\nUser answered:", 1)[0].strip()

    if last_ai_message != expected_preview:
        return False

    latest_reply_lower = extract_latest_user_reply(raw_prompt).lower()
    latest_reply_tokens = set(re.findall(r"[a-z]+", latest_reply_lower))

    if latest_reply_tokens & _EDIT_OR_NEGATION_WORDS:
        return False

    return bool(
        (latest_reply_tokens & _CONFIRMATION_WORDS)
        or any(tok.startswith("yes") for tok in latest_reply_tokens)
    )


# ---------------------------------------------------------------------------
# Team & Firm Settings Endpoints (Kept on Supabase)
# ---------------------------------------------------------------------------


@app.get("/api/users/{user_id}/email-config")
async def get_user_email_config(user_id: str):
    """Returns the user's configured outbound Gmail address and whether an App Password is saved."""
    connection = None
    try:
        connection = await open_supabase_connection()
        row = await connection.fetchrow(
            """
            SELECT outbound_email, email_app_password
            FROM public.profiles
            WHERE id = $1::uuid;
            """,
            user_id,
        )
        if not row:
            return {"outbound_email": "", "has_app_password": False}
        return {
            "outbound_email": (row["outbound_email"] or "").strip(),
            "has_app_password": bool((row["email_app_password"] or "").strip()),
        }
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error))
    finally:
        if connection is not None:
            await connection.close()


@app.post("/api/users/{user_id}/email-config")
async def update_user_email_config(user_id: str, payload: UserEmailConfigModel):
    """Saves per-user outbound Gmail address and optional 16-char Gmail App Password."""
    connection = None
    try:
        cleaned_email = (payload.outbound_email or "").strip()
        cleaned_password = (payload.app_password or "").strip() or None
        connection = await open_supabase_connection()
        await connection.execute(
            """
            UPDATE public.profiles
            SET outbound_email = $2,
                email_app_password = COALESCE($3, email_app_password)
            WHERE id = $1::uuid;
            """,
            user_id,
            cleaned_email,
            cleaned_password,
        )
        return {
            "status": "success",
            "message": "Your personal outbound email settings were saved.",
        }
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error))
    finally:
        if connection is not None:
            await connection.close()


@app.post("/api/firms/{firm_id}/users/{target_user_id}/approve")
async def approve_team_member(
    firm_id: str,
    target_user_id: str,
    x_user_id: Optional[str] = Header(default=None, alias="X-User-Id"),
):
    """Approves a pending lawyer profile within the given firm."""
    connection = None
    try:
        if not firm_id or not target_user_id:
            return {"status": "error", "message": "Firm ID and user ID are required."}

        connection = await open_supabase_connection()
        updated_row = await connection.fetchrow(
            """
            UPDATE public.profiles
            SET status = 'approved'
            WHERE firm_id = $1::uuid AND id = $2::uuid
            RETURNING status, full_name, email, role;
            """,
            firm_id,
            target_user_id,
        )
        if updated_row and updated_row["status"] == "approved":
            firm_row = await connection.fetchrow(
                """
                SELECT firm_name, email_sender, contact_email
                FROM public.firm_settings
                WHERE id = $1::uuid;
                """,
                firm_id,
            )
            firm_name = (firm_row["firm_name"] if firm_row else None) or "Your Law Firm"
            admin_sender, admin_password = await fetch_user_email_credentials(x_user_id)
            sender_email = admin_sender or ((firm_row["email_sender"] if firm_row else None) or "")
            contact_email = (firm_row["contact_email"] if firm_row else None) or sender_email

            receipt_result = await anyio.to_thread.run_sync(
                send_user_approval_receipt_email,
                firm_name,
                sender_email,
                updated_row["full_name"] or "",
                updated_row["email"] or "",
                updated_row["role"] or "member",
                contact_email,
                admin_password or None,
            )
            return {
                "status": "success",
                "message": "User approved",
                "receipt_email_sent": receipt_result["sent"],
                "receipt_id": receipt_result["receipt_id"],
                "receipt_message": receipt_result["message"],
            }
        return {"status": "error", "message": "Could not update user."}
    except Exception as error:
        return {"status": "error", "error": str(error)}
    finally:
        if connection is not None:
            await connection.close()


@app.get("/api/firms/{firm_id}/team")
async def list_firm_team_members(firm_id: str):
    """Lists all user profiles associated with `firm_id` for the Admin Team page."""
    connection = None
    try:
        if not firm_id:
            return []
        connection = await open_supabase_connection()
        team_rows = await connection.fetch(
            """
            SELECT id, full_name, email, role, status
            FROM public.profiles
            WHERE firm_id = $1::uuid
            ORDER BY created_at ASC;
            """,
            firm_id,
        )
        return [dict(row) for row in team_rows] if team_rows else []
    except Exception as error:
        print(f"⚠️ Failed to load team members: {type(error).__name__}")
        return []
    finally:
        if connection is not None:
            await connection.close()


@app.get("/api/firms/{firm_id}/get-next-invoice-id")
async def get_next_invoice_id(firm_id: str):
    """Atomically increments and formats the firm's next invoice sequence number."""
    connection = None
    try:
        connection = await open_supabase_connection()
        result = await connection.fetchrow(
            """
            UPDATE public.firm_settings
            SET next_invoice_number = COALESCE(next_invoice_number, 1) + 1
            WHERE id = $1::uuid
            RETURNING next_invoice_number - 1, firm_name;
            """,
            firm_id,
        )
        if result:
            sequence_number = result[0] or 1
        else:
            sequence_number = 1

        formatted_number = str(sequence_number).zfill(3)
        return {"invoice_id": f"INV-{formatted_number}"}
    except Exception as error:
        return {"error": str(error)}
    finally:
        if connection is not None:
            await connection.close()


@app.get("/api/firms/{firm_id}/settings")
async def get_firm_settings(firm_id: str):
    """Returns firm profile, banking info, and linked cloud workbook pointers."""
    try:
        return await fetch_firm_settings_row(firm_id)
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error))


@app.post("/api/firms/{firm_id}/settings")
async def update_firm_settings(firm_id: str, settings: FirmSettingsModel):
    """Saves firm branding, banking info, and optional cloud-ledger pointers."""
    connection = None
    try:
        connection = await open_supabase_connection()
        await connection.execute(
            """
            INSERT INTO public.firm_settings (
                id, firm_name, address_line1, address_line2, email_sender,
                bank_name, account_number, ifsc_code, logo_url, pan_number,
                contact_number, contact_email, bank_branch,
                storage_provider, workbook_id, invoices_folder_id, updated_at
            )
            VALUES (
                $1::uuid, $2, $3, $4, $5,
                $6, $7, $8, $9, $10,
                $11, $12, $13,
                $14, $15, $16, NOW()
            )
            ON CONFLICT (id) DO UPDATE SET
                firm_name = EXCLUDED.firm_name,
                address_line1 = EXCLUDED.address_line1,
                address_line2 = EXCLUDED.address_line2,
                email_sender = EXCLUDED.email_sender,
                bank_name = EXCLUDED.bank_name,
                account_number = EXCLUDED.account_number,
                ifsc_code = EXCLUDED.ifsc_code,
                logo_url = EXCLUDED.logo_url,
                pan_number = EXCLUDED.pan_number,
                contact_number = EXCLUDED.contact_number,
                contact_email = EXCLUDED.contact_email,
                bank_branch = EXCLUDED.bank_branch,
                storage_provider = COALESCE(EXCLUDED.storage_provider, public.firm_settings.storage_provider),
                workbook_id = COALESCE(EXCLUDED.workbook_id, public.firm_settings.workbook_id),
                invoices_folder_id = COALESCE(EXCLUDED.invoices_folder_id, public.firm_settings.invoices_folder_id),
                updated_at = NOW();
            """,
            firm_id,
            settings.firm_name,
            settings.address_line1,
            settings.address_line2,
            settings.email_sender,
            settings.bank_name,
            settings.account_number,
            settings.ifsc_code,
            settings.logo_url,
            settings.pan_number,
            settings.contact_number,
            settings.contact_email,
            settings.bank_branch,
            settings.storage_provider,
            settings.workbook_id,
            settings.invoices_folder_id,
        )
        return {
            "status": "success",
            "message": f"Settings for firm {firm_id} updated successfully.",
        }
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error))
    finally:
        if connection is not None:
            await connection.close()


# ---------------------------------------------------------------------------
# Cloud Spreadsheet Initialization & Client Save Confirmation Endpoints
# ---------------------------------------------------------------------------


@app.post("/api/firms/{firm_id}/storage/init")
async def initialize_firm_cloud_ledger(
    firm_id: str,
    payload: InitializeStorageRequestModel,
    x_storage_token: Optional[str] = Header(default=None, alias="X-Storage-Token"),
):
    """
    Creates a new Google Sheet (with `Clients` and `Transactions` tabs) in the
    firm's Google Drive—or validates/initializes an existing `workbook_id`—and
    saves the non-secret `storage_provider` and `workbook_id` in `firm_settings`.
    """
    try:
        firm_settings = await fetch_firm_settings_row(firm_id)
        resolved_firm_name = (
            (payload.firm_name or "").strip()
            or (firm_settings.get("firm_name") or "").strip()
            or "Law Firm"
        )
        parsed_workbook_id = extract_google_spreadsheet_id(payload.existing_workbook_id)
        parsed_folder_id = extract_google_drive_folder_id(
            payload.existing_invoices_folder_id
        ) or firm_settings.get("invoices_folder_id")

        context = StorageConnectionContext(
            provider="google",
            access_token=(x_storage_token or "").strip(),
            workbook_id=parsed_workbook_id,
            invoices_folder_id=parsed_folder_id,
        )
        storage_provider = create_firm_storage_provider(context)
        workbook_info = await storage_provider.initialize_firm_workbook(resolved_firm_name)

        # Persist only non-secret workbook & Drive folder pointers on the firm's settings row
        connection = await open_supabase_connection()
        try:
            await connection.execute(
                """
                INSERT INTO public.firm_settings (
                    id, firm_name, storage_provider, workbook_id, invoices_folder_id, updated_at
                )
                VALUES ($1::uuid, $2, $3, $4, $5, NOW())
                ON CONFLICT (id) DO UPDATE SET
                    storage_provider = EXCLUDED.storage_provider,
                    workbook_id = EXCLUDED.workbook_id,
                    invoices_folder_id = COALESCE(EXCLUDED.invoices_folder_id, public.firm_settings.invoices_folder_id),
                    updated_at = NOW();
                """,
                firm_id,
                resolved_firm_name,
                "google",
                workbook_info.workbook_id,
                workbook_info.invoices_folder_id,
            )
        finally:
            await connection.close()

        return {
            "status": "success",
            "storage_provider": "google",
            "workbook_id": workbook_info.workbook_id,
            "workbook_url": workbook_info.workbook_url,
            "workbook_title": workbook_info.workbook_title,
            "invoices_folder_id": workbook_info.invoices_folder_id,
            "invoices_folder_url": workbook_info.invoices_folder_url,
            "workbook_is_public": workbook_info.workbook_is_public,
            "invoices_folder_is_public": workbook_info.invoices_folder_is_public,
            "security_warning": workbook_info.security_warning,
        }
    except CloudStorageError as storage_err:
        return translate_storage_error_to_json_response(storage_err)
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error))


@app.post("/api/firms/{firm_id}/clients/save")
async def confirm_and_save_inferred_client(
    firm_id: str,
    client_payload: ConfirmClientSaveRequestModel,
    x_storage_token: Optional[str] = Header(default=None, alias="X-Storage-Token"),
    x_storage_provider: Optional[str] = Header(default=None, alias="X-Storage-Provider"),
):
    """
    Persists client details inferred during invoice drafting into the firm's
    `Clients` spreadsheet tab ONLY after the lawyer explicitly confirms saving.
    """
    try:
        firm_settings = await fetch_firm_settings_row(firm_id)
        storage_provider = resolve_storage_provider_for_request(
            firm_settings, x_storage_token, x_storage_provider
        )

        if client_payload.overwrite_existing:
            was_updated = await storage_provider.update_existing_client(
                client_name=client_payload.name,
                address_line1=client_payload.address_line1,
                address_line2=client_payload.address_line2 or "",
                address_line3=client_payload.address_line3 or "",
                new_email=client_payload.email,
            )
            if was_updated:
                return {
                    "status": "success",
                    "message": "Updated client details in your Google Sheet.",
                }

        new_client = ClientRecord(
            name=client_payload.name,
            address_line1=client_payload.address_line1,
            address_line2=client_payload.address_line2 or "",
            address_line3=client_payload.address_line3 or "",
            email=client_payload.email,
        )
        await storage_provider.upsert_client_record(new_client)
        return {
            "status": "success",
            "message": "Saved client profile to your Google Sheet.",
        }
    except CloudStorageError as storage_err:
        return translate_storage_error_to_json_response(storage_err)
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error))


# ---------------------------------------------------------------------------
# Main Conversational Agent Endpoint (Zero-DB for Clients & Financials)
# ---------------------------------------------------------------------------


@app.post("/api/firms/{firm_id}/prompt-to-invoice", response_model=None)
async def prompt_to_invoice_generator(
    firm_id: str,
    request_body: PromptRequestModel,
    x_storage_token: Optional[str] = Header(default=None, alias="X-Storage-Token"),
    x_storage_provider: Optional[str] = Header(default=None, alias="X-Storage-Provider"),
):
    prompt_text = str(request_body.prompt)
    user_id = request_body.user_id

    # 1. Load firm settings from Supabase & instantiate per-request Google Sheets provider
    try:
        firm_data = await fetch_firm_settings_row(firm_id)
        if not firm_data:
            firm_data = {"firm_name": "Unknown Firm"}
        storage_provider = resolve_storage_provider_for_request(
            firm_data, x_storage_token, x_storage_provider
        )
        # Ensure workbook is configured before running ledger workflows
        storage_provider.require_workbook_id()
    except CloudStorageError as storage_err:
        return translate_storage_error_to_json_response(storage_err)

    # 2. Fetch candidate clients from the firm's Google Sheet for address auto-fill & disambiguation
    matched_clients: List[ClientRecord] = []
    client_directory_context = ""
    try:
        matched_clients = await storage_provider.search_clients_for_prompt(prompt_text)
        client_directory_context = build_client_directory_prompt_context(
            prompt_text, matched_clients
        )
    except CloudStorageError as storage_err:
        return translate_storage_error_to_json_response(storage_err)
    except Exception as error:
        print(f"⚠️ Could not load client directory from spreadsheet: {type(error).__name__}")

    email_extraction_rule = (
        "\n\n<email_extraction_rule>\n"
        "If the user provides an email address anywhere in their request, you MUST "
        "extract it and place it in the 'client.email' field of your JSON response. "
        "Do not leave it null if an email is present.\n"
        "</email_extraction_rule>"
    )
    financial_calculation_rule = (
        "\n\n<financial_calculation_rule>\n"
        "By default, set 'gst' to 0.0 and ensure 'total' equals 'subtotal'. ONLY "
        "calculate and add GST if the user explicitly asks for it (e.g., 'with GST' or 'add 18% tax').\n"
        "</financial_calculation_rule>"
    )
    firm_identity_context = (
        f"\n\n<firm_identity>\nFIRM NAME: {firm_data.get('firm_name') or 'Law Firm'}\n"
        "Always refer to this exact firm name in summaries and responses.\n</firm_identity>"
    )
    enriched_prompt = (
        prompt_text
        + firm_identity_context
        + client_directory_context
        + email_extraction_rule
        + financial_calculation_rule
    )

    # 3. Pass 1 LLM Inference
    try:
        llm_response = await anyio.to_thread.run_sync(
            generate_json_for_invoice_from_prompt, enriched_prompt
        )
    except Exception as error:
        print(f"⚠️ LLM execution failed: {type(error).__name__}")
        raise HTTPException(status_code=500, detail="Failed to generate AI response.")

    if llm_response.get("status") == "clarification":
        return JSONResponse(
            content={"status": "clarification", "message": llm_response["message"]}
        )

    if llm_response.get("status") == "error":
        return JSONResponse(
            status_code=502,
            content={
                "status": "error",
                "message": llm_response.get("message", "AI service returned an error."),
            },
        )

    ai_json: Dict[str, Any] = llm_response.get("data", {})
    if ai_json.get("status") == "clarification":
        return JSONResponse(
            content={"status": "clarification", "message": ai_json["message"]}
        )

    action = ai_json.get("action", "draft_invoice")

    # =========================================================================
    # BRANCH A: DRAFT INVOICE
    # =========================================================================
    if action == "draft_invoice":
        # Deterministic guard: if the user only gave a partial/first name (missing surname)
        # matching existing client(s) in the directory, ask for confirmation before drafting.
        partial_matches = find_partial_only_client_matches(prompt_text, matched_clients)
        if partial_matches:
            options_list = ", ".join(partial_matches[:8])
            return JSONResponse(
                content={
                    "status": "clarification",
                    "message": (
                        f"I found existing client(s) matching that partial name: {options_list}. "
                        "Are you billing one of these clients (please reply with their full name), "
                        "or is this a new client?"
                    ),
                }
            )

        client_data = ai_json.get("client", {})
        address_obj = client_data.get("address", {})

        if not address_obj.get("line1"):
            return JSONResponse(
                content={
                    "status": "clarification",
                    "message": (
                        "I don't have an address on file for this client. "
                        "Could you please provide their full address?"
                    ),
                }
            )

        client_name = (client_data.get("name") or "").strip()
        prompt_client_email = (client_data.get("email") or "").strip() or None
        line1 = (address_obj.get("line1") or "").strip()
        line2 = (address_obj.get("line2") or "").strip()
        line3 = (address_obj.get("line3") or "").strip()

        # Check if these client details were newly inferred from the conversation
        # so the lawyer can confirm saving them once the PDF is generated.
        pending_client_save = determine_pending_client_save_payload(
            existing_clients=matched_clients,
            drafted_name=client_name,
            line1=line1,
            line2=line2,
            line3=line3,
            drafted_email=prompt_client_email,
        )

        try:
            validated_invoice = InvoicePayloadModel(**ai_json)
        except Exception:
            raise HTTPException(status_code=500, detail="Invalid invoice structure generated.")

        invoice_dict = validated_invoice.model_dump()

        # Assign official sequential invoice number from Supabase `firm_settings` if needed
        invoice_id = (invoice_dict.get("invoice_number") or "").strip()
        if (
            not invoice_id
            or invoice_id == "."
            or len(invoice_id) <= 2
            or invoice_id in ("PENDING-ID", "Provided by System (if available)")
        ):
            safe_id_data = await get_next_invoice_id(firm_id)
            if "error" in safe_id_data:
                invoice_id = f"SYS-INV-{str(uuid.uuid4())[:4].upper()}"
            else:
                invoice_id = safe_id_data["invoice_id"]
            invoice_dict["invoice_number"] = invoice_id

        full_firm_slug = sanitize_filename_segment(
            firm_data.get("firm_name") or "Firm", fallback="Firm"
        )
        safe_client_slug = sanitize_filename_segment(client_name, fallback="Client")
        output_filename = f"{full_firm_slug}_{safe_client_slug}_{invoice_id}.pdf"

        for addr_key in ("line1", "line2", "line3"):
            if invoice_dict["client"]["address"].get(addr_key) is None:
                invoice_dict["client"]["address"][addr_key] = ""

        # Render PDF via headless Chromium (Playwright)
        try:
            async with PDF_RENDER_SEMAPHORE:
                await anyio.to_thread.run_sync(
                    generate_invoice_pdf,
                    invoice_dict,
                    firm_data,
                    request_body.user_name or "User",
                    output_filename,
                )
        except Exception as error:
            print(f"⚠️ PDF generation error: {type(error).__name__}")
            raise HTTPException(status_code=500, detail="PDF could not be generated.")

        output_dir = "/tmp" if os.getenv("AWS_LAMBDA_FUNCTION_NAME") else repo_root_dir
        pdf_file_path = os.path.join(output_dir, output_filename)
        if not os.path.exists(pdf_file_path):
            raise HTTPException(status_code=500, detail="PDF file was not created.")

        # Upload generated PDF directly into the firm's own Google Drive `Invoices`
        # folder and link its clickable Drive URL inside the `Transactions` sheet.
        drive_invoice_url: Optional[str] = None
        try:
            drive_upload_result = await save_invoice_pdf_to_firm_drive(
                storage_provider=storage_provider,
                local_file_path=pdf_file_path,
                pdf_filename=output_filename,
                firm_name=firm_data.get("firm_name") or "Law Firm",
                user_name=request_body.user_name or "User",
                client_name=client_name or "Client",
            )
            drive_invoice_url = drive_upload_result.web_view_link
            storage_reference_path = drive_upload_result.web_view_link

            # If an Invoices folder was lazily created for the first time, persist its non-secret ID
            resolved_folder_id = storage_provider.connection_context.invoices_folder_id
            if resolved_folder_id and not firm_data.get("invoices_folder_id"):
                conn = await open_supabase_connection()
                try:
                    await conn.execute(
                        "UPDATE public.firm_settings SET invoices_folder_id = $1 WHERE id = $2::uuid",
                        resolved_folder_id,
                        firm_id,
                    )
                finally:
                    await conn.close()
        except Exception as error:
            print(f"⚠️ Google Drive PDF upload skipped: {type(error).__name__}")
            storage_reference_path = output_filename

        # Resolve target recipient email (from prompt first, falling back to firm's `Clients` sheet)
        target_email: Optional[str] = prompt_client_email
        if not target_email and client_name:
            try:
                target_email = await storage_provider.get_client_email_by_name(client_name)
            except Exception:
                target_email = None

        email_delivered_to: Optional[str] = None
        user_sender_email, user_app_password = await fetch_user_email_credentials(user_id)
        sender_email = user_sender_email or (firm_data.get("email_sender") or "").strip()
        if target_email and sender_email:
            mcp_server_params = StdioServerParameters(
                command=sys.executable,
                args=[os.path.join(repo_root_dir, "src/intelligence/tools/email_mcp_service.py")],
                env=dict(os.environ),
            )
            try:
                async with stdio_client(mcp_server_params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as mcp_session:
                        await mcp_session.initialize()
                        mcp_result = await mcp_session.call_tool(
                            "send_invoice_on_email",
                            arguments={
                                "target_email": target_email,
                                "pdf_file_path": pdf_file_path,
                                "client_name": client_name,
                                "sender_email": sender_email,
                                "app_password": user_app_password,
                                "firm_name": firm_data.get("firm_name") or "Our Legal Firm",
                            },
                        )
                        mcp_text = "".join(
                            block.text for block in mcp_result.content if hasattr(block, "text")
                        )
                        if mcp_text.startswith("Success"):
                            email_delivered_to = target_email
            except Exception as error:
                print(f"⚠️ Email MCP delivery failed: {type(error).__name__}")

        # Record the EARNING row in the firm's Google Sheet (`Transactions` tab)
        service_descriptions = [
            srv.get("details", "Legal Service") for srv in invoice_dict.get("services", [])
        ]
        detailed_description = "Services: " + ", ".join(service_descriptions)
        safe_total_amount = float(invoice_dict.get("total") or 0.0)

        try:
            earning_tx = TransactionRecord(
                invoice_id=invoice_id,
                transaction_type="EARNING",
                amount=safe_total_amount,
                party_name=client_name,
                description=detailed_description,
                reference_file=storage_reference_path,
                created_by=user_id,
            )
            await storage_provider.upsert_financial_transaction(earning_tx)
        except CloudStorageError as storage_err:
            if os.path.exists(pdf_file_path):
                os.remove(pdf_file_path)
            return translate_storage_error_to_json_response(storage_err)

        response_headers: Dict[str, str] = {}
        if email_delivered_to:
            response_headers["X-Email-Status"] = email_delivered_to
        if drive_invoice_url:
            response_headers["X-Drive-Invoice-Url"] = drive_invoice_url
        if pending_client_save is not None:
            encoded_client_prompt = base64.b64encode(
                json.dumps(pending_client_save).encode("utf-8")
            ).decode("ascii")
            response_headers["X-Pending-Client-Save"] = encoded_client_prompt

        # Always stream the PDF back so the lawyer gets their local download AND
        # sees email delivery + client-save confirmation banners in chat.
        return FileResponse(
            path=pdf_file_path,
            filename=output_filename,
            media_type="application/pdf",
            headers=response_headers,
            background=BackgroundTask(os.remove, pdf_file_path),
        )

    # =========================================================================
    # BRANCH B: LOG EXPENSE
    # =========================================================================
    if action == "log_expense":
        connection = await open_supabase_connection()
        try:
            counter_row = await connection.fetchrow(
                """
                UPDATE public.firm_settings
                SET next_expense_number = COALESCE(next_expense_number, 1) + 1
                WHERE id = $1::uuid
                RETURNING next_expense_number - 1, firm_name;
                """,
                firm_id,
            )
        finally:
            await connection.close()

        if counter_row:
            exp_seq = counter_row[0] or 1
            expense_id = f"EXP-{str(exp_seq).zfill(3)}"
        else:
            expense_id = f"EXP-{str(uuid.uuid4())[:6].upper()}"

        expense_amount = float(ai_json.get("amount", 0.0))
        vendor_name = (ai_json.get("vendor_name") or "Unknown Vendor").strip()
        expense_description = (ai_json.get("description") or "Firm Expense").strip()

        try:
            expense_tx = TransactionRecord(
                invoice_id=expense_id,
                transaction_type="EXPENSE",
                amount=expense_amount,
                party_name=vendor_name,
                description=expense_description,
                created_by=user_id,
            )
            await storage_provider.upsert_financial_transaction(expense_tx)
        except CloudStorageError as storage_err:
            return translate_storage_error_to_json_response(storage_err)

        return {
            "status": "success",
            "message": (
                f"Successfully logged expense {expense_id} of ₹{expense_amount:g} "
                f"to {vendor_name} in your Google Sheet."
            ),
        }

    # =========================================================================
    # BRANCH C: ANALYZE FINANCIALS (DASHBOARD)
    # =========================================================================
    if action == "analyze_financials":
        try:
            all_transactions = await storage_provider.list_all_transactions()
            aggregated_summary_text = build_financial_analysis_summary(all_transactions)

            analyst_prompt = (
                "[SYSTEM NOTE: RAW FINANCIAL DATA]\n"
                f"FIRM NAME: {firm_data.get('firm_name') or 'Law Firm'}\n"
                f"<user_request>\n{prompt_text}\n</user_request>\n\n"
                "<instruction>\n"
                "Filter the summaries below based on the user's requested timeframe "
                "and build the requested charts.\n"
                "</instruction>\n\n"
                f"<financial_data>\n{aggregated_summary_text}\n</financial_data>"
            )

            second_llm_response = await anyio.to_thread.run_sync(
                generate_json_for_invoice_from_prompt, analyst_prompt
            )

            if second_llm_response.get("status") != "success":
                return JSONResponse(
                    content={
                        "status": "error",
                        "message": (
                            "The AI analyzed your sheet data but failed to format "
                            "the visual dashboard. Please try rephrasing your timeframe."
                        ),
                    }
                )

            dashboard_json = second_llm_response.get("data", {})
            if "executive_summary" not in dashboard_json:
                dashboard_json["executive_summary"] = (
                    "Here is your financial analysis from your firm's Google Sheet."
                )
            return JSONResponse(content=dashboard_json)

        except CloudStorageError as storage_err:
            return translate_storage_error_to_json_response(storage_err)
        except Exception as error:
            print(f"⚠️ Financial analysis failed: {type(error).__name__}")
            raise HTTPException(status_code=500, detail="Failed to analyze ledger data.")

    # =========================================================================
    # BRANCH D: UPDATE CLIENT (WITH USER CONFIRMATION BEFORE OVERWRITING SHEET)
    # =========================================================================
    if action == "update_client":
        client_name = (ai_json.get("client_name") or "").strip()
        new_name = (ai_json.get("new_name") or "").strip() or None
        new_address = ai_json.get("new_address", {}) or {}
        new_email = (ai_json.get("new_email") or "").strip() or None

        if not client_name:
            return JSONResponse(
                content={
                    "status": "error",
                    "message": "Client name is missing for the update.",
                }
            )

        line1 = (new_address.get("line1") or "").strip()
        line2 = (new_address.get("line2") or "").strip()
        line3 = (new_address.get("line3") or "").strip()

        # Require explicit confirmation of the exact current preview before overwriting
        if not user_confirmed_client_update_in_chat(
            prompt_text, client_name, line1, line2, line3, new_email, new_name
        ):
            preview_message = build_client_update_preview_message(
                client_name, line1, line2, line3, new_email, new_name
            )
            return JSONResponse(
                content={
                    "status": "clarification",
                    "message": preview_message,
                }
            )

        try:
            was_updated = await storage_provider.update_existing_client(
                client_name=client_name,
                address_line1=line1,
                address_line2=line2,
                address_line3=line3,
                new_email=new_email,
                new_name=new_name,
            )
            if was_updated:
                display_updated = (
                    f"{client_name} → {new_name}"
                    if new_name and new_name.lower() != client_name.lower()
                    else client_name
                )
                msg = f"Successfully updated {display_updated} in your Google Sheet."
            else:
                msg = (
                    f"I couldn't find an existing client named '{client_name}' "
                    "in your Clients sheet to update."
                )
            return JSONResponse(content={"status": "success", "message": msg})
        except CloudStorageError as storage_err:
            return translate_storage_error_to_json_response(storage_err)

    # =========================================================================
    # BRANCH E: RESEND INVOICE
    # =========================================================================
    if action == "resend_invoice":
        invoice_id_to_resend = (ai_json.get("invoice_id") or "").strip()
        target_emails: List[str] = ai_json.get("target_emails") or []

        if not invoice_id_to_resend or not target_emails:
            return JSONResponse(
                content={
                    "status": "error",
                    "message": (
                        "I need both the invoice ID and at least one recipient "
                        "email address to resend an invoice."
                    ),
                }
            )

        try:
            matched_tx = await storage_provider.get_transaction_by_invoice_id(
                invoice_id=invoice_id_to_resend,
                expected_type="EARNING",
            )
        except CloudStorageError as storage_err:
            return translate_storage_error_to_json_response(storage_err)

        if matched_tx is None:
            return JSONResponse(
                content={
                    "status": "error",
                    "message": (
                        f"I couldn't find invoice {invoice_id_to_resend} in your "
                        "Transactions sheet."
                    ),
                }
            )

        storage_reference = (matched_tx.reference_file or "").strip()
        client_name = matched_tx.party_name or "Client"
        user_sender_email, user_app_password = await fetch_user_email_credentials(user_id)
        sender_email = user_sender_email or (firm_data.get("email_sender") or "").strip()

        # If `reference_file` in the sheet is empty or not yet a Google Drive link/ID,
        # search the firm's Google Drive for an already-stored PDF matching `invoice_id`
        # and automatically backfill its clickable Drive link into the `Transactions` row.
        if not extract_google_drive_file_id(storage_reference):
            try:
                discovered_pdf = await find_existing_drive_invoice_pdf(
                    storage_provider=storage_provider,
                    invoice_id=invoice_id_to_resend,
                )
                if discovered_pdf is not None:
                    storage_reference = discovered_pdf.web_view_link
                    matched_tx.reference_file = discovered_pdf.web_view_link
                    await storage_provider.upsert_financial_transaction(matched_tx)
            except CloudStorageError as storage_err:
                return translate_storage_error_to_json_response(storage_err)

        if not storage_reference:
            return JSONResponse(
                content={
                    "status": "error",
                    "message": (
                        f"Invoice {invoice_id_to_resend} is recorded in your sheet, "
                        "but no linked or matching PDF was found in your Google Drive."
                    ),
                }
            )

        output_dir = "/tmp" if os.getenv("AWS_LAMBDA_FUNCTION_NAME") else repo_root_dir
        local_pdf_path = os.path.join(output_dir, f"resend_{invoice_id_to_resend}.pdf")

        try:
            await download_invoice_pdf_from_firm_drive(
                storage_provider=storage_provider,
                file_reference_or_url=storage_reference,
                destination_local_path=local_pdf_path,
                invoice_id_fallback=invoice_id_to_resend,
            )
        except CloudStorageError as storage_err:
            return translate_storage_error_to_json_response(storage_err)
        except Exception as error:
            return JSONResponse(
                content={
                    "status": "error",
                    "message": (
                        f"Found invoice {invoice_id_to_resend} in your sheet, "
                        f"but could not download the PDF from Google Drive ({type(error).__name__})."
                    ),
                }
            )

        mcp_server_params = StdioServerParameters(
            command=sys.executable,
            args=[os.path.join(repo_root_dir, "src/intelligence/tools/email_mcp_service.py")],
            env=dict(os.environ),
        )
        sent_to: List[str] = []
        failed_to: List[str] = []

        try:
            async with stdio_client(mcp_server_params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as mcp_session:
                    await mcp_session.initialize()
                    for recipient in target_emails:
                        try:
                            mcp_res = await mcp_session.call_tool(
                                "send_invoice_on_email",
                                arguments={
                                    "target_email": recipient,
                                    "pdf_file_path": local_pdf_path,
                                    "client_name": client_name,
                                    "sender_email": sender_email,
                                    "app_password": user_app_password,
                                    "firm_name": firm_data.get("firm_name") or "Our Legal Firm",
                                },
                            )
                            res_text = "".join(
                                block.text for block in mcp_res.content if hasattr(block, "text")
                            )
                            if res_text.startswith("Success"):
                                sent_to.append(recipient)
                            else:
                                failed_to.append(recipient)
                        except Exception:
                            failed_to.append(recipient)
        except Exception:
            return JSONResponse(
                content={
                    "status": "error",
                    "message": "Failed to connect to the email service.",
                }
            )
        finally:
            if os.path.exists(local_pdf_path):
                os.remove(local_pdf_path)

        if sent_to and not failed_to:
            summary_msg = (
                f"Invoice {invoice_id_to_resend} was successfully resent to "
                f"{', '.join(sent_to)}."
            )
        elif sent_to and failed_to:
            summary_msg = (
                f"Invoice {invoice_id_to_resend} was sent to {', '.join(sent_to)}, "
                f"but failed for {', '.join(failed_to)}."
            )
        else:
            summary_msg = f"Failed to resend invoice {invoice_id_to_resend}."

        return JSONResponse(
            content={
                "status": "success" if sent_to else "error",
                "message": summary_msg,
            }
        )

    return JSONResponse(
        status_code=400,
        content={"status": "error", "message": f"Unsupported action '{action}'."},
    )
