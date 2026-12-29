"""
Supabase Auth & Firm Metadata Migration Script.

Purpose:
    Updates `public.firm_settings` non-destructively so each law firm can link
    its own external cloud spreadsheet (e.g., Google Sheets) as its financial
    and client ledger.

Security Design:
    - Supabase ONLY stores login/team profiles (`public.profiles`, `public.firms`)
      and non-sensitive firm metadata (`public.firm_settings`).
    - Only non-secret pointers (`storage_provider`, `workbook_id`, and
      `invoices_folder_id`) are stored here so approved members of the same firm
      resolve the same shared Google Sheet and Google Drive Invoices folder.
    - OAuth access tokens, client directories, and financial transactions are
      NEVER stored in this database.
"""

import os
from typing import List, Tuple

import psycopg2
from dotenv import load_dotenv


def get_database_connection_url() -> str:
    """Loads environment variables and returns the required Supabase Postgres URL."""
    load_dotenv()
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is missing from the environment. Check your .env file."
        )
    return database_url


def migrate_firm_settings_for_cloud_ledger() -> None:
    """
    Idempotently adds cloud-ledger pointer columns (`storage_provider` and
    `workbook_id`) to `public.firm_settings` without altering existing firm rows.
    """
    database_url = get_database_connection_url()
    connection = None

    try:
        connection = psycopg2.connect(database_url, connect_timeout=15)
        with connection.cursor() as cursor:
            # Add non-secret pointer columns for the firm's external ledger sheet
            # and Google Drive invoice PDF archive folder.
            cursor.execute(
                """
                ALTER TABLE public.firm_settings
                ADD COLUMN IF NOT EXISTS storage_provider TEXT,
                ADD COLUMN IF NOT EXISTS workbook_id TEXT,
                ADD COLUMN IF NOT EXISTS invoices_folder_id TEXT;
                """
            )

            # Add per-user outbound Gmail SMTP credentials on `public.profiles`
            # so each individual lawyer sends invoices from their own email account.
            cursor.execute(
                """
                ALTER TABLE public.profiles
                ADD COLUMN IF NOT EXISTS outbound_email TEXT,
                ADD COLUMN IF NOT EXISTS email_app_password TEXT;
                """
            )

            # Verify that the expected columns now exist on firm_settings and profiles.
            cursor.execute(
                """
                SELECT table_name, column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND (
                    (table_name = 'firm_settings' AND column_name IN ('storage_provider', 'workbook_id', 'invoices_folder_id'))
                    OR
                    (table_name = 'profiles' AND column_name IN ('outbound_email', 'email_app_password'))
                  )
                ORDER BY table_name, column_name;
                """
            )
            verified_columns: List[Tuple[str, str]] = cursor.fetchall()

        connection.commit()
        print(
            "✅ public.firm_settings migrated successfully. "
            f"Verified columns: {verified_columns}"
        )

    except Exception as error:
        if connection is not None:
            connection.rollback()
        print(f"⚠️ Failed to migrate public.firm_settings: {error}")
        raise

    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    migrate_firm_settings_for_cloud_ledger()
