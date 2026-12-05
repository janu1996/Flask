
import os
import smtplib
import secrets
import hmac

from email.message import EmailMessage



def generate_otp():
    return str(secrets.randbelow(900000) + 100000)


def otp_hash(user_id, code):
    """Create a keyed hash for an OTP."""
    secret = os.getenv("OTP_SECRET")

    if not secret:
        raise RuntimeError("Set OTP_SECRET in .env")

    message = f"{user_id}:{code}".encode("utf-8")

    return hmac.new(
        secret.encode("utf-8"),
        message,
        "sha256"
    ).hexdigest()


def send_email(email, subject, body):
    """Common SMTP email sender."""

    sender = os.getenv("SMTP_USER")
    password = os.getenv("SMTP_PASSWORD")

    if not sender or not password:
        raise RuntimeError(
            "Set SMTP_USER and SMTP_PASSWORD in .env"
        )

    message = EmailMessage()
    message["From"] = sender
    message["To"] = email
    message["Subject"] = subject
    message.set_content(body)

    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    port = int(os.getenv("SMTP_PORT", "587"))

    with smtplib.SMTP(host, port, timeout=15) as server:
        server.starttls()
        server.login(sender, password)
        server.send_message(message)


def send_verification_email(email, otp):
    """Send registration verification OTP."""

    body = f"""
Welcome to NEXORA!

Your email verification OTP is:

{otp}

This OTP expires in 10 minutes.

If you did not create this account, please ignore this email.

NEXORA Team
"""

    send_email(
        email,
        "Verify your NEXORA registration",
        body
    )


def send_password_reset_email(email, otp):
    """Send password reset OTP."""

    body = f"""
Hello,

We received a request to reset your NEXORA account password.

Your password reset OTP is:

{otp}

This OTP expires in 10 minutes.
You have a maximum of 5 attempts.

If you did not request this password reset, please ignore this email.

NEXORA Team
"""

    send_email(
        email,
        "NEXORA Password Reset OTP",
        body
    )
