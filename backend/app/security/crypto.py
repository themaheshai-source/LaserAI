"""Cryptographic primitives: scrypt password hashing, signed cookies, CSRF tokens, and RFC 6238 TOTP MFA."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import Optional
from urllib.parse import quote

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer


# --- Password Hashing (Memory-hard scrypt, OWASP/NIST compliant) ---

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Password must be at least 12 characters long.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return (
        f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(derived).decode('ascii')}"
    )


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_b64, dk_b64 = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(dk_b64.encode("ascii"))
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


# --- Opaque Tokens & Hashing ---

def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# --- Signed Cookies (itsdangerous) ---

def sign_session_cookie(token: str, secret_key: str, salt: str) -> str:
    serializer = URLSafeTimedSerializer(secret_key, salt=salt)
    return serializer.dumps({"t": token})


def unsign_session_cookie(
    cookie_value: str, secret_key: str, salt: str, max_age_seconds: int
) -> Optional[str]:
    if not cookie_value:
        return None
    serializer = URLSafeTimedSerializer(secret_key, salt=salt)
    try:
        data = serializer.loads(cookie_value, max_age=max_age_seconds)
        token = data.get("t")
        return str(token) if token else None
    except (BadSignature, SignatureExpired, Exception):
        return None


# --- RFC 6238 TOTP MFA (Google Authenticator / Authy compatible) ---

def generate_totp_secret() -> str:
    raw = secrets.token_bytes(20)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _totp_at_counter(secret_b32: str, counter: int, digits: int = 6) -> str:
    padded = secret_b32.upper() + "=" * ((8 - len(secret_b32) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{code_int:0{digits}d}"


def generate_totp_code(secret_b32: str, timestamp: Optional[float] = None, interval: int = 30) -> str:
    ts = time.time() if timestamp is None else timestamp
    return _totp_at_counter(secret_b32, int(ts // interval))


def verify_totp_code(
    secret_b32: str,
    code: str,
    timestamp: Optional[float] = None,
    interval: int = 30,
    valid_window: int = 1,
) -> bool:
    cleaned = (code or "").strip().replace(" ", "")
    if not cleaned.isdigit() or len(cleaned) != 6:
        return False
    ts = time.time() if timestamp is None else timestamp
    current_counter = int(ts // interval)
    for delta in range(-valid_window, valid_window + 1):
        expected = _totp_at_counter(secret_b32, current_counter + delta)
        if hmac.compare_digest(cleaned, expected):
            return True
    return False


def build_totp_provisioning_uri(secret_b32: str, email: str, issuer: str = "LaserAI Admin") -> str:
    label = quote(f"{issuer}:{email}")
    issuer_q = quote(issuer)
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={issuer_q}&algorithm=SHA1&digits=6&period=30"
