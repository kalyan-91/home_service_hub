import os
import smtplib
import ssl
from email.message import EmailMessage


def _env(name, default=""):
    """Read an environment variable and strip spaces, quotes and line breaks."""
    return (os.environ.get(name, default) or "").strip().strip('"').strip("'").strip()


def mail_configured():
    return all(_env(k) for k in ("MAIL_HOST", "MAIL_USER", "MAIL_PASSWORD", "MAIL_FROM"))


def send_email(to, subject, body, attachment=None):
    """Sends a plain-text email. attachment = (filename, pdf_bytes) is optional.
    Raises an error if it cannot be sent."""
    if not mail_configured():
        raise RuntimeError("Mail settings are missing")

    host = _env("MAIL_HOST")
    port = int(_env("MAIL_PORT", "587") or "587")
    user = _env("MAIL_USER")
    # Remove any spaces from the key/password
    password = _env("MAIL_PASSWORD").replace(" ", "")
    sender = _env("MAIL_FROM") or user

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if attachment:
        msg.add_attachment(attachment[1], maintype="application", subtype="pdf",
                           filename=attachment[0])

    context = ssl.create_default_context()

    # Port 465 uses SSL from the start; port 587 (or others) upgrades with STARTTLS
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=15)

    with server:
        server.ehlo()
        if port != 465:
            server.starttls(context=context)
            server.ehlo()
        server.login(user, password)
        server.send_message(msg)
    return True
