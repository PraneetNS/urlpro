import re
import smtplib
import socket
from collections.abc import Generator
from datetime import timedelta
from email.message import EmailMessage

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.handlers import Message
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app.alerts import AlertNotifier
from app.config import Settings
from app.mailer import Mailer
from app.models import PasswordReset
from tests.support import PASSWORD, Env

NEW = "a brand new password"
ADA = "ada@example.com"


class Mailbox(Message):
    def __init__(self) -> None:
        super().__init__(EmailMessage)
        self.messages: list[EmailMessage] = []

    def handle_message(self, message: EmailMessage) -> None:
        self.messages.append(message)

    def last_token(self) -> str:
        body = self.messages[-1].get_payload(decode=True).decode()
        return re.search(r"https://app\.rcpt\.example/reset#token=([\w-]{40,})\s", body)[1]


@pytest.fixture
def mailbox() -> Generator[Mailbox, None, None]:
    """A real SMTP server on this machine."""
    box = Mailbox()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        box.port = probe.getsockname()[1]
    controller = Controller(box, hostname="127.0.0.1", port=box.port)
    controller.start()
    yield box
    controller.stop()


@pytest.fixture
def mail_env(mailbox: Mailbox) -> Env:
    return Env(
        smtp_host="127.0.0.1",
        smtp_port=mailbox.port,
        smtp_security="none",
        smtp_from="ShortTrace <no-reply@rcpt.example>",
    )


@pytest.fixture
def ada(mail_env: Env) -> TestClient:
    return mail_env.signed_in(ADA)


def _forgot(env: Env, email: str = ADA):
    return env.client.post("/api/auth/forgot", json={"email": email})


def _reset(env: Env, token: str, password: str = NEW, **kwargs):
    body = {"token": token, "new_password": password}
    return env.browser().post("/api/auth/reset", json=body, **kwargs)


def _login(env: Env, password: str) -> int:
    body = {"email": ADA, "password": password}
    return env.browser().post("/api/auth/login", json=body).status_code


def test_reset_by_email(mail_env: Env, ada: TestClient, mailbox: Mailbox) -> None:
    assert _forgot(mail_env, " ADA@example.com ").status_code == 202
    (message,) = mailbox.messages
    assert message["To"] == ADA
    assert message["From"] == "ShortTrace <no-reply@rcpt.example>"
    assert message["Auto-Submitted"] == "auto-generated"
    token = mailbox.last_token()
    with mail_env.sf() as db:
        assert db.execute(select(PasswordReset.token_hash)).scalar_one() != token
    # Asking changes nothing yet.
    assert _login(mail_env, PASSWORD) == 200

    done = _reset(mail_env, token)
    assert done.json() == {"email": ADA}
    assert "rcpt_session" in done.headers["set-cookie"]
    assert ada.get("/api/auth/me").status_code == 401
    assert (_login(mail_env, PASSWORD), _login(mail_env, NEW)) == (401, 200)
    assert "was changed" in mailbox.messages[-1]["Subject"]


def test_token_works_once_and_voids_the_others(
    mail_env: Env, ada: TestClient, mailbox: Mailbox
) -> None:
    _forgot(mail_env)
    first = mailbox.last_token()
    _forgot(mail_env)
    second = mailbox.last_token()
    assert first != second
    # A token is not used up by a password that is refused.
    assert _reset(mail_env, second, "short").status_code == 422
    assert _reset(mail_env, second).status_code == 200
    for token in (second, first, "nonsense", ""):
        assert _reset(mail_env, token, "yet another password").status_code == 400
    assert _login(mail_env, NEW) == 200


def test_token_expires_and_a_password_change_voids_it(
    mail_env: Env, ada: TestClient, mailbox: Mailbox
) -> None:
    _forgot(mail_env)
    with mail_env.sf() as db:
        db.execute(select(PasswordReset)).scalar_one().expires_at -= timedelta(minutes=61)
        db.commit()
    assert _reset(mail_env, mailbox.last_token()).status_code == 400

    _forgot(mail_env)
    token = mailbox.last_token()
    change = {"current_password": PASSWORD, "new_password": NEW}
    assert ada.post("/api/auth/password", json=change).status_code == 200
    assert "was changed" in mailbox.messages[-1]["Subject"]
    assert _reset(mail_env, token).status_code == 400


def test_reset_revokes_api_tokens(mail_env: Env, ada: TestClient, mailbox: Mailbox) -> None:
    made = ada.post("/api/tokens", json={"name": "t", "scopes": ["links:read"]}).json()
    headers = {"Authorization": f"Bearer {made['token']}"}
    assert mail_env.client.get("/api/auth/links", headers=headers).status_code == 200
    _forgot(mail_env)
    _reset(mail_env, mailbox.last_token())
    assert mail_env.client.get("/api/auth/links", headers=headers).status_code == 401


def test_unknown_address_gets_the_same_answer_and_no_mail(
    mail_env: Env, ada: TestClient, mailbox: Mailbox
) -> None:
    known, unknown = _forgot(mail_env), _forgot(mail_env, "nobody@example.com")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert [m["To"] for m in mailbox.messages] == [ADA]


def test_one_mailbox_cannot_be_flooded(mail_env: Env, ada: TestClient, mailbox: Mailbox) -> None:
    assert [_forgot(mail_env).status_code for _ in range(5)] == [202, 202, 202, 429, 429]
    assert len(mailbox.messages) == 3


def test_requests_from_other_sites_are_refused(
    mail_env: Env, ada: TestClient, mailbox: Mailbox
) -> None:
    evil = {"Origin": "https://evil.example"}
    resp = mail_env.client.post("/api/auth/forgot", json={"email": ADA}, headers=evil)
    assert resp.status_code == 403
    assert _reset(mail_env, "x", headers=evil).status_code == 403


def test_reset_is_off_without_email_settings(env: Env) -> None:
    assert env.client.get("/api/info").json()["password_reset"] is False
    assert _forgot(env).status_code == 503
    # Changing a password still works without email.
    client = env.signed_in(ADA)
    change = {"current_password": PASSWORD, "new_password": NEW}
    assert client.post("/api/auth/password", json=change).status_code == 200


def test_info_says_when_reset_is_available(mail_env: Env) -> None:
    assert mail_env.client.get("/api/info").json()["password_reset"] is True


# --- Sending ---


def _mailer(**settings) -> tuple[Mailer, list[bytes], list[float]]:
    alerts: list[bytes] = []
    waits: list[float] = []
    cfg = Settings(**{"smtp_host": "mail.example", "smtp_from": "a@b.example", **settings})
    notifier = AlertNotifier(
        "https://alerts.example/", post_fn=lambda _u, body: alerts.append(body)
    )
    return Mailer(cfg, notifier, sleep=waits.append), alerts, waits


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_password_is_only_sent_after_encryption(
    monkeypatch: pytest.MonkeyPatch, security: str
) -> None:
    steps: list[str] = []

    class Fake:
        def __init__(self, _host, _port, timeout, context=None) -> None:
            steps.append("tls" if context else "plain")

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            pass

        def starttls(self, context) -> None:
            assert context.check_hostname
            steps.append("starttls")

        def login(self, _user, _password) -> None:
            steps.append("login")

        def send_message(self, _message, to_addrs) -> None:
            steps.append(f"send {to_addrs}")

    monkeypatch.setattr(smtplib, "SMTP", Fake)
    monkeypatch.setattr(smtplib, "SMTP_SSL", Fake)
    mailer, _alerts, _waits = _mailer(smtp_security=security, smtp_username="u", smtp_password="p")
    assert mailer.send("ada@example.com", "Hi", "Text")
    encrypted = ["plain", "starttls"] if security == "starttls" else ["tls"]
    assert steps == [*encrypted, "login", "send ['ada@example.com']"]


def test_server_without_encryption_is_refused(mailbox: Mailbox) -> None:
    mailer, alerts, _waits = _mailer(smtp_host="127.0.0.1", smtp_port=mailbox.port)
    assert mailer.send(ADA, "Hi", "Text") is False
    assert mailbox.messages == []
    assert len(alerts) == 1


def test_outage_is_retried_then_reported_without_private_details() -> None:
    mailer, alerts, waits = _mailer(smtp_host="127.0.0.1", smtp_port=1, smtp_security="none")
    assert mailer.send(ADA, "Subject", "https://app.rcpt.example/reset#token=secret") is False
    assert waits == [2, 10]
    assert len(alerts) == 1
    assert b"ada@" not in alerts[0] and b"secret" not in alerts[0]


def test_long_headers_are_sent_as_written(mailbox: Mailbox) -> None:
    mailer = Mailer(
        Settings(
            smtp_host="127.0.0.1",
            smtp_port=mailbox.port,
            smtp_security="none",
            smtp_from="ShortTrace <no-reply@rcpt.example>",
        ),
        AlertNotifier(),
    )
    url = f"<https://rcpt.example/api/watch/unsubscribe?token={'x' * 43}>"
    assert mailer.send(ADA, "Hi", "Hello ₹", headers={"List-Unsubscribe": url})
    assert mailbox.messages[-1]["List-Unsubscribe"] == url


def test_header_injection_is_refused(mailbox: Mailbox) -> None:
    mailer, _alerts, _waits = _mailer(
        smtp_host="127.0.0.1", smtp_port=mailbox.port, smtp_security="none"
    )
    assert mailer.send("a@b.example\nBcc: evil@x.example", "Hi", "Text") is False
    assert mailbox.messages == []


@pytest.mark.parametrize(
    "settings",
    [
        {"smtp_from": ""},
        {"smtp_username": "u"},
        {"smtp_password": "p"},
        {"smtp_security": "ssl"},
    ],
)
def test_incomplete_email_settings_stop_the_api(settings: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        Settings(**{"smtp_host": "mail.example", "smtp_from": "a@b.example", **settings})
