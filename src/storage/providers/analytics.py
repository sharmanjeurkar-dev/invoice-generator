"""
Pure-Python Financial Ledger Aggregator for AI Analytics Dashboards.

Replaces the three PostgreSQL `GROUP BY TO_CHAR(created_at, 'Mon YYYY')` queries
previously executed against `public.firm_financials` in `src/api/api.py`.

Because this module operates solely on in-memory `List[TransactionRecord]`
objects returned by `BaseFirmStorageProvider.list_all_transactions()`, financial
reports and Recharts dashboards work identically regardless of whether the firm
stores its ledger in Google Sheets or Microsoft Excel.
"""

from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Tuple

from dateutil import parser as dateutil_parser

from src.storage.providers.models import TransactionRecord


def parse_transaction_datetime(raw_timestamp: str) -> datetime:
    """
    Safely parses ISO-8601 or human-entered spreadsheet timestamps into a
    timezone-aware UTC `datetime`. Falls back to epoch start only if completely
    unparseable so sorting never crashes on manual accountant edits.
    """
    if not raw_timestamp or not str(raw_timestamp).strip():
        return datetime.fromtimestamp(0, tz=timezone.utc)

    try:
        parsed_dt = dateutil_parser.parse(str(raw_timestamp).strip())
        if parsed_dt.tzinfo is None:
            return parsed_dt.replace(tzinfo=timezone.utc)
        return parsed_dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return datetime.fromtimestamp(0, tz=timezone.utc)


def format_month_year_label(timestamp_dt: datetime) -> str:
    """Formats a datetime as `'Mon YYYY'` (e.g., `'Dec 2026'`), matching Postgres `TO_CHAR`."""
    if timestamp_dt.year <= 1970:
        return "Undated"
    return timestamp_dt.strftime("%b %Y")


def _format_currency_number(amount: float) -> str:
    """Formats whole rupee amounts without trailing `.00`, and fractional amounts to 2 decimals."""
    rounded_val = round(float(amount), 2)
    if rounded_val.is_integer():
        return str(int(rounded_val))
    return f"{rounded_val:.2f}"


def build_financial_analysis_summary(
    transactions: List[TransactionRecord],
    max_recent_transactions: int = 150,
    max_grouped_rows: int = 50,
) -> str:
    """
    Aggregates raw ledger transactions into the structured text summary consumed
    by Pass 2 of the LLM (`analyze_financials` branch in `config/system_prompt.txt`).

    Sections produced:
        1. OVERALL MONTHLY CASHFLOW TOTALS (chronological monthly EARNING vs EXPENSE)
        2. RECENT TRANSACTIONS (newest first, capped to keep LLM prompt within token budget)
        3. EARNINGS BY CLIENT (Per Month, top `max_grouped_rows` by total amount)
        4. EXPENSES BY CATEGORY / VENDOR (Per Month, top `max_grouped_rows` by total amount)
    """
    if not transactions:
        return (
            "--- OVERALL MONTHLY TRENDS ---\nNo transactions recorded yet.\n\n"
            "--- EARNINGS BY CLIENT (Per Month) ---\nNone\n\n"
            "--- EXPENSES BY CATEGORY (Per Month) ---\nNone"
        )

    # Pair each transaction with its parsed datetime and sort newest-first
    dated_transactions: List[Tuple[datetime, TransactionRecord]] = [
        (parse_transaction_datetime(tx.created_at), tx) for tx in transactions
    ]
    dated_transactions.sort(key=lambda pair: pair[0], reverse=True)

    # Accumulators
    monthly_totals: Dict[str, Dict[str, float]] = defaultdict(
        lambda: {"EARNING": 0.0, "EXPENSE": 0.0, "sort_ts": 0.0}
    )
    earnings_by_month_and_client: Dict[Tuple[str, str], float] = defaultdict(float)
    expenses_by_month_and_vendor: Dict[Tuple[str, str], float] = defaultdict(float)

    for tx_datetime, tx in dated_transactions:
        month_label = format_month_year_label(tx_datetime)
        tx_amount = float(tx.amount or 0.0)

        monthly_bucket = monthly_totals[month_label]
        monthly_bucket[tx.transaction_type] += tx_amount
        monthly_bucket["sort_ts"] = max(monthly_bucket["sort_ts"], tx_datetime.timestamp())

        if tx.transaction_type == "EARNING":
            client_label = (tx.party_name or "").strip() or "Unknown"
            earnings_by_month_and_client[(month_label, client_label)] += tx_amount
        else:
            vendor_label = (tx.party_name or "").strip() or "General/Unknown"
            expenses_by_month_and_vendor[(month_label, vendor_label)] += tx_amount

    # 1. Chronological monthly overview + capped recent raw rows
    sorted_months = sorted(
        monthly_totals.items(), key=lambda item: item[1]["sort_ts"]
    )
    monthly_overview_parts = [
        (
            f"{month}: Earnings ₹{_format_currency_number(totals['EARNING'])}, "
            f"Expenses ₹{_format_currency_number(totals['EXPENSE'])}"
        )
        for month, totals in sorted_months
    ]

    recent_row_parts = [
        (
            f"[{tx_dt.strftime('%Y-%m-%d') if tx_dt.year > 1970 else 'Undated'}] "
            f"{tx.transaction_type}: {tx.party_name or 'Unknown'} "
            f"₹{_format_currency_number(tx.amount)}"
        )
        for tx_dt, tx in dated_transactions[:max_recent_transactions]
    ]

    # 2. Top grouped earnings by (Month, Client)
    sorted_client_earnings = sorted(
        earnings_by_month_and_client.items(),
        key=lambda item: item[1],
        reverse=True,
    )[:max_grouped_rows]
    client_earnings_parts = [
        f"{month} - {client}: ₹{_format_currency_number(total)}"
        for (month, client), total in sorted_client_earnings
    ]

    # 3. Top grouped expenses by (Month, Vendor/Category)
    sorted_vendor_expenses = sorted(
        expenses_by_month_and_vendor.items(),
        key=lambda item: item[1],
        reverse=True,
    )[:max_grouped_rows]
    vendor_expense_parts = [
        f"{month} - {vendor}: ₹{_format_currency_number(total)}"
        for (month, vendor), total in sorted_vendor_expenses
    ]

    return (
        "--- OVERALL MONTHLY TRENDS ---\n"
        + (" | ".join(monthly_overview_parts) if monthly_overview_parts else "None")
        + "\nRecent Entries: "
        + (" | ".join(recent_row_parts) if recent_row_parts else "None")
        + "\n\n--- EARNINGS BY CLIENT (Per Month) ---\n"
        + (" | ".join(client_earnings_parts) if client_earnings_parts else "None")
        + "\n\n--- EXPENSES BY CATEGORY (Per Month) ---\n"
        + (" | ".join(vendor_expense_parts) if vendor_expense_parts else "None")
    )
