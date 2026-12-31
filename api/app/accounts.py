"""Accounts, cookie sessions and link ownership checks."""

import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_db
from app.erasure import delete_account
from app.hot_cache import HotCache
from app.links import link_url, load_link_or_404
from app.mailer import Mailer, password_changed_email, reset_email
from app.models import ApiToken, Link, PasswordReset, User, UserSession
from app.rate_limit import get_client_ip
from app.security import hash_password, hash_token, verify_owner_token, verify_password
from app.throttle import Limit, client_subject, refund_attempt, reserve_attempt

SESSION_COOKIE = "rcpt_session"
SESSION_LIFETIME = timedelta(days=30)
RESET_LIFETIME = timedelta(hours=1)
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 256

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Compared against when an email is unknown, so timing does not reveal which emails exist.
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


TOKEN_PREFIX = "rcpt_"
Scope = Literal["links:read", "links:write", "stats:read", "domains", "webhooks"]


class CredentialsRequest(BaseModel):
    email: str
    password: str


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class DeleteAccountRequest(BaseModel):
    current_password: str
    # Has no default: what happens to the links must be a choice.
    delete_links: bool


class UserResponse(BaseModel):
    email: str


class OwnedLinkItem(BaseModel):
    code: str
    domain: str | None
    short_url: str
    target_url: str
    status: str
    disabled: bool
    created_at: datetime


class ClaimRequest(BaseModel):
    owner_token: str


def extract_bearer_token(
    authorization: str | None,
    fallback_header: str | None = None,
) -> str | None:
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    if fallback_header and fallback_header.strip():
        return fallback_header.strip()
    return None


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; everything stored is UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def too_many_attempts(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many attempts. Try again later.",
        headers={"Retry-After": str(retry_after)},
    )


def session_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> User | None:
    """The person signed in with a cookie. API tokens do not count."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    return db.execute(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(
            UserSession.token_hash == hash_token(token),
            UserSession.expires_at > datetime.now(UTC),
        )
    ).scalar_one_or_none()


def _sign_in_required() -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in required.")


def require_session_user(user: Annotated[User | None, Depends(session_user)]) -> User:
    if user is None:
        raise _sign_in_required()
    return user


def optional_user(scope: Scope) -> Callable[..., User | None]:
    """The account behind a sign-in cookie, or behind an API token that has this scope."""

    def find_user(
        db: Annotated[Session, Depends(get_db)],
        by_cookie: Annotated[User | None, Depends(session_user)],
        authorization: Annotated[str | None, Header()] = None,
    ) -> User | None:
        raw = extract_bearer_token(authorization) or ""
        if not raw.startswith(TOKEN_PREFIX):
            return by_cookie
        token = db.execute(
            select(ApiToken).where(ApiToken.token_hash == hash_token(raw))
        ).scalar_one_or_none()
        expires_at = as_utc(token.expires_at) if token is not None else None
        if token is None or (expires_at is not None and expires_at <= datetime.now(UTC)):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired API token."
            )
        if scope not in token.scopes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This API token does not have the {scope} scope.",
            )
        return db.get_one(User, token.user_id)

    return find_user


def require_user(scope: Scope) -> Callable[..., User]:
    def find_user(user: Annotated[User | None, Depends(optional_user(scope))]) -> User:
        if user is None:
            raise _sign_in_required()
        return user

    return find_user


def authorize_owner(link: Link, *, token: str | None, user: User | None) -> None:
    """Allow the claiming account or whoever holds the owner token."""
    if user is not None and link.owner_id == user.id:
        return
    if token and token.startswith(TOKEN_PREFIX):
        token = None
    if token:
        if verify_owner_token(token, link.owner_token_hash):
            return
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid owner token.")
    if user is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="This link belongs to someone else."
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Owner token or sign-in required."
    )


def _origin_of(url: str) -> str:
    return "/".join(url.split("/")[:3]).lower()


def build_origin_check(cfg: Settings) -> Callable[[Request], None]:
    """Refuse browser writes from other sites. SameSite cookies are the first line of defence."""
    allowed = {_origin_of(u) for u in (cfg.base_url, cfg.web_base_url, *cfg.cors_origin_list)}

    def check_origin(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin is not None and origin.lower() not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Request origin is not allowed."
            )

    return check_origin


def _check_new_password(password: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Password must be {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters.",
        )


def _confirm_password(db: Session, user: User, password: str) -> None:
    """Ask for the password again, so an unlocked browser is not enough to take over."""
    limits = [Limit("confirm_pw", str(user.id), 10, 900)]
    retry_after = reserve_attempt(db, limits)
    if retry_after is not None:
        raise too_many_attempts(retry_after)
    if len(password) > MAX_PASSWORD_LENGTH or not verify_password(password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="The current password is wrong."
        )
    refund_attempt(db, limits)


def register_account_routes(app: FastAPI, cfg: Settings, cache: HotCache, mail: Mailer) -> None:
    check_origin = Depends(build_origin_check(cfg))
    secure_cookie = cfg.base_url.lower().startswith("https://")

    def _start_session(db: Session, response: Response, user: User) -> None:
        now = datetime.now(UTC)
        token = secrets.token_urlsafe(32)
        db.execute(
            delete(UserSession).where(UserSession.user_id == user.id, UserSession.expires_at <= now)
        )
        db.add(
            UserSession(
                user_id=user.id,
                token_hash=hash_token(token),
                expires_at=now + SESSION_LIFETIME,
            )
        )
        db.commit()
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=int(SESSION_LIFETIME.total_seconds()),
            path="/api",
            secure=secure_cookie,
            httponly=True,
            samesite="strict",
        )

    @app.post(
        "/api/auth/register",
        response_model=UserResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[check_origin],
        tags=["accounts"],
    )
    def register(
        payload: CredentialsRequest,
        request: Request,
        response: Response,
        db: Annotated[Session, Depends(get_db)],
    ) -> UserResponse:
        email = payload.email.strip().lower()
        if len(email) > 254 or not email.isprintable() or not _EMAIL_RE.match(email):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Enter a valid email address.",
            )
        _check_new_password(payload.password)
        ip = client_subject(get_client_ip(request, cfg.trusted_proxy_list))
        retry_after = reserve_attempt(db, [Limit("register_ip", ip, 10, 3600)])
        if retry_after is not None:
            raise too_many_attempts(retry_after)

        user = User(email=email, password_hash=hash_password(payload.password))
        db.add(user)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            ) from exc
        _start_session(db, response, user)
        return UserResponse(email=user.email)

    @app.post(
        "/api/auth/login",
        response_model=UserResponse,
        dependencies=[check_origin],
        tags=["accounts"],
    )
    def login(
        payload: CredentialsRequest,
        request: Request,
        response: Response,
        db: Annotated[Session, Depends(get_db)],
    ) -> UserResponse:
        email = payload.email.strip().lower().replace("\x00", "")
        ip = client_subject(get_client_ip(request, cfg.trusted_proxy_list))
        limits = [
            Limit("login_ip", ip, 10, 900),
            Limit("login_email", email, 50, 900),
        ]
        retry_after = reserve_attempt(db, limits)
        if retry_after is not None:
            raise too_many_attempts(retry_after)

        user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        matches = len(payload.password) <= MAX_PASSWORD_LENGTH and verify_password(
            payload.password, user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
        )
        if user is None or not matches:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong email or password."
            )
        refund_attempt(db, limits)
        _start_session(db, response, user)
        return UserResponse(email=user.email)

    @app.post("/api/auth/logout", dependencies=[check_origin], tags=["accounts"])
    def logout(
        request: Request,
        response: Response,
        db: Annotated[Session, Depends(get_db)],
    ) -> dict[str, bool]:
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(token)))
            db.commit()
        response.delete_cookie(
            SESSION_COOKIE, path="/api", secure=secure_cookie, httponly=True, samesite="strict"
        )
        return {"signed_out": True}

    @app.post(
        "/api/auth/password",
        response_model=UserResponse,
        dependencies=[check_origin],
        tags=["accounts"],
    )
    def change_password(
        payload: PasswordChangeRequest,
        response: Response,
        tasks: BackgroundTasks,
        user: Annotated[User, Depends(require_session_user)],
        db: Annotated[Session, Depends(get_db)],
    ) -> UserResponse:
        """Change the password and sign out every other browser."""
        _check_new_password(payload.new_password)
        _confirm_password(db, user, payload.current_password)
        _replace_password(db, response, tasks, user, payload.new_password)
        return UserResponse(email=user.email)

    def _replace_password(
        db: Session, response: Response, tasks: BackgroundTasks, user: User, password: str
    ) -> None:
        user.password_hash = hash_password(password)
        # Every other browser and every reset link still in a mailbox stops working.
        for model in (UserSession, PasswordReset):
            db.execute(delete(model).where(model.user_id == user.id))
        _start_session(db, response, user)
        tasks.add_task(mail.send, user.email, *password_changed_email(cfg))

    @app.post(
        "/api/auth/forgot",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[check_origin],
        tags=["accounts"],
    )
    def forgot_password(
        payload: ForgotPasswordRequest,
        request: Request,
        tasks: BackgroundTasks,
        db: Annotated[Session, Depends(get_db)],
    ) -> dict[str, bool]:
        """Email a reset link. The answer is the same whether or not the account exists."""
        if not mail.enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Password reset is not set up on this server.",
            )
        email = payload.email.strip().lower().replace("\x00", "")
        ip = client_subject(get_client_ip(request, cfg.trusted_proxy_list))
        # The second limit keeps strangers from flooding someone's mailbox.
        limits = [Limit("forgot_ip", ip, 10, 3600), Limit("forgot_email", email, 3, 3600)]
        retry_after = reserve_attempt(db, limits)
        if retry_after is not None:
            raise too_many_attempts(retry_after)

        now = datetime.now(UTC)
        db.execute(delete(PasswordReset).where(PasswordReset.expires_at <= now))
        user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if user is not None:
            token = secrets.token_urlsafe(32)
            db.add(
                PasswordReset(
                    user_id=user.id, token_hash=hash_token(token), expires_at=now + RESET_LIFETIME
                )
            )
            minutes = int(RESET_LIFETIME.total_seconds() // 60)
            # Sent after the response, so its timing does not reveal that the account exists.
            tasks.add_task(mail.send, user.email, *reset_email(cfg, token, minutes))
        db.commit()
        return {"accepted": True}

    @app.post(
        "/api/auth/reset",
        response_model=UserResponse,
        dependencies=[check_origin],
        tags=["accounts"],
    )
    def reset_password(
        payload: ResetPasswordRequest,
        response: Response,
        tasks: BackgroundTasks,
        db: Annotated[Session, Depends(get_db)],
    ) -> UserResponse:
        """Set a new password with a token from the email, and sign in."""
        _check_new_password(payload.new_password)
        # Deleting the token is what uses it up, so two parallel requests cannot both succeed.
        user_id = db.execute(
            delete(PasswordReset)
            .where(
                PasswordReset.token_hash == hash_token(payload.token),
                PasswordReset.expires_at > datetime.now(UTC),
            )
            .returning(PasswordReset.user_id)
        ).scalar_one_or_none()
        if user_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This reset link has expired or was already used. Ask for a new one.",
            )
        user = db.get_one(User, user_id)
        # Addresses are not verified at sign-up. If a stranger opened this account with someone
        # else's address, their API tokens must not outlive the real owner's reset.
        db.execute(delete(ApiToken).where(ApiToken.user_id == user.id))
        _replace_password(db, response, tasks, user, payload.new_password)
        return UserResponse(email=user.email)

    @app.post(
        "/api/auth/delete",
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[check_origin],
        tags=["accounts"],
    )
    def remove_account(
        payload: DeleteAccountRequest,
        user: Annotated[User, Depends(require_session_user)],
        db: Annotated[Session, Depends(get_db)],
    ) -> Response:
        """Delete the account for good. This cannot be undone."""
        _confirm_password(db, user, payload.current_password)
        for key in delete_account(db, user, delete_links=payload.delete_links):
            cache.purge(key)
        response = Response(status_code=status.HTTP_204_NO_CONTENT)
        response.delete_cookie(
            SESSION_COOKIE, path="/api", secure=secure_cookie, httponly=True, samesite="strict"
        )
        return response

    @app.get("/api/auth/me", response_model=UserResponse, tags=["accounts"])
    def me(user: Annotated[User, Depends(require_session_user)]) -> UserResponse:
        return UserResponse(email=user.email)

    @app.get("/api/auth/links", response_model=list[OwnedLinkItem], tags=["accounts"])
    def my_links(
        user: Annotated[User, Depends(require_user("links:read"))],
        db: Annotated[Session, Depends(get_db)],
    ) -> list[OwnedLinkItem]:
        links = (
            db.execute(
                select(Link)
                .where(Link.owner_id == user.id, Link.status != "deleted")
                .order_by(Link.id.desc())
            )
            .scalars()
            .all()
        )
        return [
            OwnedLinkItem(
                code=link.code,
                domain=link.host,
                short_url=link_url(cfg, link),
                target_url=link.target_url,
                status=link.status,
                disabled=link.disabled_at is not None,
                created_at=link.created_at,
            )
            for link in links
        ]

    @app.post(
        "/api/links/{code}/claim",
        response_model=OwnedLinkItem,
        dependencies=[check_origin],
        tags=["accounts"],
    )
    def claim_link(
        code: str,
        payload: ClaimRequest,
        user: Annotated[User, Depends(require_user("links:write"))],
        db: Annotated[Session, Depends(get_db)],
        domain: str | None = None,
    ) -> OwnedLinkItem:
        found = load_link_or_404(db, code, domain)
        link = db.execute(
            select(Link)
            .where(Link.id == found.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        ).scalar_one()
        if not verify_owner_token(payload.owner_token.strip(), link.owner_token_hash):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Invalid owner token."
            )
        if link.status == "deleted":
            raise HTTPException(
                status_code=status.HTTP_410_GONE, detail="This link has been deleted."
            )
        if link.owner_id is not None and link.owner_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This link was already claimed by another account.",
            )
        link.owner_id = user.id
        db.commit()
        return OwnedLinkItem(
            code=link.code,
            domain=link.host,
            short_url=link_url(cfg, link),
            target_url=link.target_url,
            status=link.status,
            disabled=link.disabled_at is not None,
            created_at=link.created_at,
        )
