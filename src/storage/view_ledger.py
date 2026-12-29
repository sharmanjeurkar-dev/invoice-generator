"""
Firm Cloud-Ledger Linkage Diagnostic Utility (Retired Postgres Financial Reader).

Background:
    Previously, this script queried `SELECT * FROM firm_financials` directly
    from Supabase PostgreSQL. Under the zero-DB cloud-spreadsheet architecture,
    client directories and financial ledgers live exclusively inside each law
    firm's own Google Sheet (never in Supabase).

What this script does now:
    Inspects ONLY non-sensitive `public.firm_settings` metadata (firm name,
    configured `storage_provider`, and whether a `workbook_id` is linked) to
    help verify onboarding without exposing any client PII or earnings.
"""

import os

import psycopg2
from dotenv import load_dotenv

load_dotenv()


def inspect_firm_cloud_ledger_links() -> None:
    """Prints non-sensitive cloud-ledger linkage status for registered firms."""
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        print("⚠️ DATABASE_URL is not set in .env.")
        return

    connection = None
    try:
        connection = psycopg2.connect(database_url, connect_timeout=15)
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, firm_name, storage_provider,
                       CASE WHEN workbook_id IS NOT NULL AND workbook_id <> ''
                            THEN 'LINKED'
                            ELSE 'NOT_LINKED'
                       END AS ledger_status
                FROM public.firm_settings
                ORDER BY updated_at DESC NULLS LAST;
                """
            )
            rows = cursor.fetchall()

        print("\n🔗 --- FIRM CLOUD LEDGER LINKAGE STATUS (ZERO-DB MODE) ---")
        print("Note: Client & financial rows reside in each firm's Google Sheet, not in Supabase.\n")
        if not rows:
            print("No firms registered in public.firm_settings yet.")
            return

        for firm_id, firm_name, provider, status in rows:
            print(
                f"Firm: {firm_name or 'Unnamed'} ({firm_id}) | "
                f"Provider: {provider or 'unconfigured'} | Sheet: {status}"
            )

    except Exception as error:
        print(f"⚠️ Error inspecting firm linkage metadata: {error}")
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    inspect_firm_cloud_ledger_links()
