"""Send plain-text account emails through any SMTP provider.

``python -m app.mailer you@example.com`` sends a test message.
"""

import logging
import smtplib
import ssl
import sys
import time
from collections.abc import Callable
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from app.alerts import AlertNotifier
from app.config import Settings, get_settings

logger = logging.getLogger("receipts.api.mail")

TIMEOUT_SECONDS = 15
RETRY_DELAYS_SECONDS = (2, 10)
# Python scrambles headers that do not fit on a line, and mail apps then ignore a long
# List-Unsubscribe address. 998 is the limit in the standard.
MAIL_POLICY = policy.default.clone(max_line_length=998)


class Mailer:
    def __init__(
        self,
        cfg: Settings,
        alerts: AlertNotifier,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._cfg = cfg
        self._alerts = alerts
        self._sleep = sleep

    @property
    def enabled(self) -> bool:
        return bool(self._cfg.smtp_host)

    def send(
        self,
        to: str,
        subject: str,
        body: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> bool:
        """Send one message, trying again after short outages.

        Slow, so call it after the response. Failures are logged and raise an alert, without
        the address or the message.
        """
        if not self.enabled:
            return False
        error: Exception | None = None
        for delay in (0, *RETRY_DELAYS_SECONDS):
            if delay:
                self._sleep(delay)
            try:
                self._deliver(to, subject, body, headers=headers)
                return True
            except (smtplib.SMTPRecipientsRefused, ValueError) as exc:
                # A bad address stays bad, and is no reason to wake anyone.
                logger.warning("An email was refused: %s", type(exc).__name__)
                return False
            except (OSError, smtplib.SMTPException) as exc:
                error = exc
        logger.error("An email could not be sent: %s", type(error).__name__)
        self._alerts.notify(
            "email_failed", f"Emails cannot be sent ({type(error).__name__}). Check SMTP settings."
        )
        return False

    def _deliver(
        self,
        to: str,
        subject: str,
        body: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        cfg = self._cfg
        message = EmailMessage(policy=MAIL_POLICY)
        message["From"] = cfg.smtp_from
        message["To"] = to
        message["Subject"] = subject
        message["Date"] = formatdate()
        message["Message-ID"] = make_msgid(domain=cfg.smtp_from.rpartition("@")[2].strip("> "))
        message["Auto-Submitted"] = "auto-generated"
        for k, v in (headers or {}).items():
            message[k] = v
        message.set_content(body)

        if cfg.smtp_security == "tls":
            connection = smtplib.SMTP_SSL(
                cfg.smtp_host,
                cfg.smtp_port,
                timeout=TIMEOUT_SECONDS,
                context=ssl.create_default_context(),
            )
        else:
            connection = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=TIMEOUT_SECONDS)
        with connection:
            if cfg.smtp_security == "starttls":
                # Fails if the server does not offer it, so the password is never sent in clear.
                connection.starttls(context=ssl.create_default_context())
            if cfg.smtp_username:
                connection.login(cfg.smtp_username, cfg.smtp_password)
            connection.send_message(message, to_addrs=[to])


def reset_email(cfg: Settings, token: str, minutes: int) -> tuple[str, str]:
    # The token follows "#", so it stays out of server logs and referrer headers.
    link = f"{cfg.web_base_url.rstrip('/')}/reset#token={token}"
    return (
        "Reset your ShortTrace password",
        f"Someone asked to reset the password of your ShortTrace account.\n\n"
        f"To choose a new password, open this link within {minutes} minutes:\n\n{link}\n\n"
        "If this was not you, ignore this email. Your password stays the same.\n",
    )


def password_changed_email(cfg: Settings) -> tuple[str, str]:
    return (
        "Your ShortTrace password was changed",
        "The password of your ShortTrace account was just changed, and other browsers were signed "
        "out.\n\n"
        f"If this was not you, reset it now: {cfg.web_base_url.rstrip('/')}/account\n",
    )


def _send_test_email() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m app.mailer you@example.com")
    cfg = get_settings()
    if not cfg.smtp_host:
        raise SystemExit("SMTP_HOST is not set.")
    # Called directly, so that the provider's own error message is shown.
    Mailer(cfg, AlertNotifier())._deliver(
        sys.argv[1], "ShortTrace test email", "Email from ShortTrace works.\n"
    )
    print("Test email sent.")


if __name__ == "__main__":
    _send_test_email()
