import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings

log = logging.getLogger("paysplit.email")


def send_email(to: str, subject: str, body: str) -> None:
    if not settings.smtp_password:
        log.warning("SMTP not set. Email to %s: %s\n%s", to, subject, body)
        return

    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)

    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context) as server:
        server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(message)


def reset_link(raw_token: str) -> str:
    return f"{settings.web_base_url}/reset-password?token={raw_token}"


def verification_email(first_name: str, code: str) -> tuple[str, str]:
    subject = "Verify your PaySplit email"
    body = (
        f"Hi {first_name},\n\n"
        f"Your PaySplit verification code is {code}.\n\n"
        "Enter it on the verification page to finish setting up PaySplit. "
        "This code expires in 24 hours. If you did not sign up, ignore this email.\n"
    )
    return subject, body


def reset_password_email(first_name: str, link: str) -> tuple[str, str]:
    subject = "Reset your PaySplit password"
    body = (
        f"Hi {first_name},\n\n"
        "Use this link to set a new password. It expires in 30 minutes.\n\n"
        f"{link}\n\n"
        "If you did not ask for this, ignore this email.\n"
    )
    return subject, body


def split_summary_email(first_name: str, summary: str) -> tuple[str, str]:
    subject = "Your PaySplit salary was split"
    body = f"Hi {first_name},\n\n{summary}\n"
    return subject, body


def transfer_failed_email(
    first_name: str,
    beneficiary: str,
    amount: str,
    ref: str,
    reason: str | None = None,
) -> tuple[str, str]:
    subject = "Your PaySplit transfer failed"
    body = (
        f"Hi {first_name},\n\n"
        f"We could not send {amount} to {beneficiary} (ref {ref}).\n"
        + (f"Reason: {reason}\n" if reason else "")
        + "\nThe money stays in your salary account. Open PaySplit to see the run.\n"
    )
    return subject, body


def kyc_result_email(
    first_name: str,
    approved: bool,
    reason: str | None = None,
    account_number: str | None = None,
    bank_name: str | None = None,
) -> tuple[str, str]:
    if approved:
        subject = "Your PaySplit identity check passed"
        lines = [
            f"Hi {first_name},",
            "",
            "Your identity check passed.",
        ]
        if account_number:
            lines += ["", f"Your salary account: {account_number} ({bank_name})"]
            lines += ["", "Send your salary to this account and PaySplit splits it for you."]
        else:
            lines += ["", "Your salary account is not ready yet. Open the dashboard to try again."]
        return subject, "\n".join(lines) + "\n"

    subject = "Your PaySplit identity check needs another try"
    body = (
        f"Hi {first_name},\n\n"
        "We could not confirm your identity"
        + (f" ({reason.replace('_', ' ')})" if reason else "")
        + ".\n\n"
        "Open PaySplit and try the check again. Your details are safe.\n"
    )
    return subject, body
