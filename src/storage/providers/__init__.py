"""
Cloud Ledger Storage Providers Package.

Exposes a provider-agnostic interface for reading and writing law-firm client
directories and financial transactions in the firm's own cloud spreadsheet
(currently focused on Google Sheets, while keeping the interface open to
Microsoft Excel Online via Microsoft Graph).

No OAuth refresh tokens, client PII, or financial earnings are persisted in
Supabase by any module in this package.
"""

from typing import List

__all__: List[str] = [
    "models",
    "base",
    "analytics",
    "google_provider",
    "factory",
]
