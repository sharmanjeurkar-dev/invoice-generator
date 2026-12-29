"""
Dynamic Per-User Gmail SMTP MCP Tool for Sending Invoice PDFs.

Accepts the logged-in lawyer's own `sender_email`, `app_password`, and
`firm_name` dynamically on each tool call (no static firm-wide or global
hardcoded credentials required).
"""

from email.message import EmailMessage
import os
import smtplib

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("Ledger Email Service")

load_dotenv()


@mcp.tool()
def send_invoice_on_email(
    target_email: str,
    pdf_file_path: str,
    client_name: str,
    sender_email: str,
    app_password: str = "",
    firm_name: str = "Our Legal Firm",
) -> str:
    """Sends a generated invoice PDF from the individual lawyer's Gmail account."""
    resolved_sender = (sender_email or os.getenv("SENDER_EMAIL") or "").strip()
    resolved_password = (app_password or os.getenv("APP_PASSWORD") or "").strip()

    if not resolved_sender or not resolved_password:
        return "Error: Sender Gmail address or App Password is not configured for this user."

    if not os.path.exists(pdf_file_path):
        return "ERROR FILE NOT FOUND"

    try:
        display_firm_name = (firm_name or "Our Legal Firm").strip() or "Our Legal Firm"
        msg = EmailMessage()
        msg["Subject"] = f"Your legal invoice from {display_firm_name}: {client_name}"
        msg["From"] = resolved_sender
        msg["To"] = target_email
        msg.set_content(
            f"Hello {client_name},\n\nPlease find your generated invoice attached.\n\nBest,\n{display_firm_name}"
        )

        with open(pdf_file_path, "rb") as pdf_file:
            pdf_data = pdf_file.read()
            pdf_name = os.path.basename(pdf_file_path)
            msg.add_attachment(
                pdf_data, maintype="application", subtype="pdf", filename=pdf_name
            )

        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as smtp:
            smtp.login(user=resolved_sender, password=resolved_password)
            smtp.send_message(msg)
        return f"Success: Email delivered to {target_email}"
    except Exception as error:
        return f"Error: Failed to send email - {type(error).__name__}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
