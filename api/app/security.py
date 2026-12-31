import hashlib
import hmac
import secrets
import string

CODE_LENGTH = 7
CODE_ALPHABET = string.ascii_letters + string.digits


def generate_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def generate_owner_token() -> str:
    return secrets.token_urlsafe(32)


def hash_owner_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_owner_token(token: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_owner_token(token), expected_hash)
