import hashlib
import hmac
import secrets
import string

CODE_LENGTH = 5
OPT_IN_SHORT_CODE_LENGTH = 4
TOKEN_URL_CODE_LENGTH = 10
CODE_ALPHABET = string.ascii_letters + string.digits


def generate_code(length: int = CODE_LENGTH) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def generate_owner_token() -> str:
    return secrets.token_urlsafe(32)


def hash_owner_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_owner_token(token: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_owner_token(token), expected_hash)


# scrypt parameters follow the OWASP password storage guidance (N=2^14, r=8, p=5; 16 MiB).
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 5

GATE_CODE_LENGTH = 10
# No 0/O or 1/I/L, so codes can be read aloud.
GATE_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt).hex()}"


def verify_password(password: str, stored: str) -> bool:
    _scheme, salt_hex, digest_hex = stored.split("$")
    digest = _scrypt(password, bytes.fromhex(salt_hex))
    return hmac.compare_digest(digest, bytes.fromhex(digest_hex))


def hash_token(token: str) -> str:
    """Hash a high-entropy random token. Never use this for passwords."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_gate_code() -> str:
    raw = "".join(secrets.choice(GATE_CODE_ALPHABET) for _ in range(GATE_CODE_LENGTH))
    return f"{raw[:5]}-{raw[5:]}"


def normalize_gate_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())
