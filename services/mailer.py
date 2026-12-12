import os
import smtplib
import ssl
from email.message import EmailMessage


def mail_configured():
    return all(os.environ.get(k) for k in ("MAIL_HOST", "MAIL_USER", "MAIL_PASSWORD", "MAIL_FROM"))


def send_email(to, subject, body):
    """Sends a plain-text email. Returns False if mail settings are missing."""
    if not mail_configured():
        return False
    msg = EmailMessage()
    msg["From"] = os.environ["MAIL_FROM"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    port = int(os.environ.get("MAIL_PORT", "587"))
    with smtplib.SMTP(os.environ["MAIL_HOST"], port, timeout=15) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(os.environ["MAIL_USER"], os.environ["MAIL_PASSWORD"])
        server.send_message(msg)
    return True
