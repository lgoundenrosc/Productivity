"""Sends the monthly digest through Gmail SMTP with an app password."""
import os
import smtplib
from email.message import EmailMessage


def recipients():
    sender = os.environ.get("GMAIL_ADDRESS", "")
    to = os.environ.get("MONTHLY_DIGEST_TO") or os.environ.get("DIGEST_TO") or sender
    return [a.strip() for a in to.split(",") if a.strip()]


def send(subject, html_body, text_body="This digest is HTML. Open it in an email client that shows HTML."):
    sender = os.environ["GMAIL_ADDRESS"]
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients())
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
            s.login(sender, os.environ["GMAIL_APP_PASSWORD"])
            s.send_message(msg)
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected) as exc:
        raise RuntimeError(
            "Gmail refused the login. Check the GMAIL_ADDRESS and GMAIL_APP_PASSWORD "
            "secrets (an app password from myaccount.google.com/apppasswords, and a "
            f"Workspace admin may need to allow SMTP). {type(exc).__name__}: {exc}") from exc
