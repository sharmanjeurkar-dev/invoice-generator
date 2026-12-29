"""
New User Approval & Onboarding Receipt Email Module.

Purpose:
    Sends a verifiable online receipt email (to the newly approved lawyer, with
    a CC copy to the firm's official sender/contact address) whenever a firm
    administrator approves a new team member on `/team`.
"""

from datetime import datetime, timezone
from email.message import EmailMessage
import os
import smtplib
from typing import Optional
import uuid

from dotenv import load_dotenv

load_dotenv()


def send_user_approval_receipt_email(
    firm_name: str,
    sender_email: str,
    approved_user_name: str,
    approved_user_email: str,
    approved_user_role: str = "member",
    admin_copy_email: Optional[str] = None,
    app_password: Optional[str] = None,
) -> dict:
    """
    Dispatches an online approval receipt email via SMTP_SSL as proof of team
    onboarding using the approving admin's own Gmail credentials.
    Returns a structured status dict (`sent`, `receipt_id`, `message`).
    """
    resolved_password = (app_password or os.getenv("APP_PASSWORD") or "").strip()
    resolved_sender = (sender_email or os.getenv("SENDER_EMAIL") or "").strip()

    if not resolved_sender or not resolved_password:
        return {
            "sent": False,
            "receipt_id": None,
            "message": "Outbound email sender or APP_PASSWORD is not configured.",
        }

    if not approved_user_email or not approved_user_email.strip():
        return {
            "sent": False,
            "receipt_id": None,
            "message": "Approved user email address is missing.",
        }

    receipt_id = f"ONB-{uuid.uuid4().hex[:8].upper()}"
    timestamp_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    display_firm = (firm_name or "Your Law Firm").strip() or "Your Law Firm"
    display_user = (approved_user_name or approved_user_email).strip()

    message = EmailMessage()
    message["Subject"] = f"[{receipt_id}] Access Approved: {display_user} added to {display_firm}"
    message["From"] = resolved_sender
    message["To"] = approved_user_email.strip()

    cc_target = (admin_copy_email or resolved_sender).strip()
    if cc_target and cc_target.lower() != approved_user_email.strip().lower():
        message["Cc"] = cc_target

    plain_body = (
        f"Online Onboarding & Access Approval Receipt\n"
        f"===========================================\n"
        f"Receipt ID:     {receipt_id}\n"
        f"Firm:           {display_firm}\n"
        f"Approved User:  {display_user} ({approved_user_email.strip()})\n"
        f"Assigned Role:  {approved_user_role}\n"
        f"Status:         Approved (2FA Verified by Firm Admin)\n"
        f"Timestamp:      {timestamp_utc}\n\n"
        f"This email serves as an official record that {display_user} has been "
        f"granted access to {display_firm}'s workspace.\n"
    )
    message.set_content(plain_body)

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as smtp:
            smtp.login(user=resolved_sender, password=resolved_password)
            smtp.send_message(message)
        return {
            "sent": True,
            "receipt_id": receipt_id,
            "message": f"Approval receipt {receipt_id} emailed to {approved_user_email.strip()}.",
        }
    except Exception as error:
        return {
            "sent": False,
            "receipt_id": receipt_id,
            "message": f"Failed to send approval receipt email ({type(error).__name__}).",
        }
