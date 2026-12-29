"""
Firm-Owned Cloud Drive Invoice PDF Storage Service.

Security & Privacy Guarantee:
    Replaces the legacy Supabase Storage `"Invoices"` bucket completely.
    Generated invoice PDFs are uploaded directly into the law firm's own Google
    Drive (`<Firm Name> - Invoices` folder) using the lawyer's short-lived
    per-request OAuth token—never stored in Supabase Storage or developer S3.

    Returns clickable `https://drive.google.com/file/d/<FILE_ID>/view` links
    that are written directly into the `reference_file` column of the firm's
    `Transactions` Google Sheet, and also resolves pre-existing PDFs already
    stored in the firm's Google Drive.
"""

from typing import Optional

from src.storage.providers.base import BaseFirmStorageProvider
from src.storage.providers.models import DrivePdfFileResult


async def save_invoice_pdf_to_firm_drive(
    storage_provider: BaseFirmStorageProvider,
    local_file_path: str,
    pdf_filename: str,
    firm_name: str = "Law Firm",
    user_name: str = "User",
    client_name: str = "Client",
) -> DrivePdfFileResult:
    """
    Uploads a locally rendered invoice PDF into the firm's nested Google Drive
    folder hierarchy (`<Firm Name> - Invoices / <User Name> / <Client Name> /`)
    reusing existing folders at each level, and returns its clickable `web_view_link`.
    """
    return await storage_provider.upload_invoice_pdf_to_drive(
        local_pdf_path=local_file_path,
        pdf_filename=pdf_filename,
        firm_name=firm_name,
        user_name=user_name,
        client_name=client_name,
    )


async def find_existing_drive_invoice_pdf(
    storage_provider: BaseFirmStorageProvider,
    invoice_id: str,
) -> Optional[DrivePdfFileResult]:
    """
    Checks if an invoice PDF matching `invoice_id` already exists in the firm's
    Google Drive so it can be linked directly into `Transactions.reference_file`.
    """
    return await storage_provider.find_existing_invoice_pdf_in_drive(
        invoice_id=invoice_id
    )


async def download_invoice_pdf_from_firm_drive(
    storage_provider: BaseFirmStorageProvider,
    file_reference_or_url: str,
    destination_local_path: str,
    invoice_id_fallback: Optional[str] = None,
) -> str:
    """
    Downloads an invoice PDF from the firm's Google Drive (by clickable Drive
    link, raw file ID, or automatic Drive search by `invoice_id_fallback`) into
    `destination_local_path` (e.g. `/tmp` on AWS Lambda) for emailing.
    """
    return await storage_provider.download_invoice_pdf_from_drive(
        file_reference_or_url=file_reference_or_url,
        destination_local_path=destination_local_path,
        invoice_id_fallback=invoice_id_fallback,
    )
