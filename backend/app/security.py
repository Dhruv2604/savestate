from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from typing import Any, Optional

# ── Password Hashing (stdlib OWASP scrypt — zero C-extension risk) ───────────

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(derived).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_b64, dk_b64 = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# ── Session Tokens (HMAC-SHA256 signed JWT-compatible payload) ───────────────

_EPHEMERAL_SECRET = secrets.token_urlsafe(32)


def _signing_secret() -> bytes:
    secret = os.environ.get("SAVESTATE_AUTH_SECRET") or os.environ.get("API_SECRET_KEY") or _EPHEMERAL_SECRET
    return secret.encode("utf-8")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def issue_access_token(user_id: str, email: str, org_id: str, role: str, ttl_seconds: int = 86400 * 7) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(
        json.dumps(
            {
                "sub": user_id,
                "email": email,
                "org": org_id,
                "role": role,
                "iat": now,
                "exp": now + ttl_seconds,
                "jti": secrets.token_hex(8),
            },
            separators=(",", ":"),
        ).encode()
    )
    msg = f"{header}.{payload}".encode("ascii")
    sig = _b64url(hmac.new(_signing_secret(), msg, hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def verify_access_token(token: str) -> Optional[dict[str, Any]]:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header, payload, sig = parts
        msg = f"{header}.{payload}".encode("ascii")
        expected = _b64url(hmac.new(_signing_secret(), msg, hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        claims = json.loads(_b64url_decode(payload))
        if int(claims.get("exp", 0)) < int(time.time()):
            return None
        return claims
    except Exception:
        return None


# ── RBAC Hierarchy ───────────────────────────────────────────────────────────

ROLE_RANK = {"viewer": 1, "member": 2, "admin": 3, "owner": 4}


def has_role(actual_role: str, required_role: str) -> bool:
    return ROLE_RANK.get(actual_role, 0) >= ROLE_RANK.get(required_role, 99)


# ── Sensitive Data Redaction ─────────────────────────────────────────────────

_SENSITIVE_KEY_RE = re.compile(
    r"(api[_-]?key|secret|password|passwd|authorization|bearer|access[_-]?token|refresh[_-]?token|"
    r"id_token|client_secret|private_key|credit[_-]?card|card[_-]?number|cvv|cvc|ssn|cookie|set-cookie)",
    re.IGNORECASE,
)


def redact_sensitive(value: Any, *, depth: int = 0) -> Any:
    """Recursively redact sensitive keys in JSON-like input/output payloads before persisting/displaying."""
    if depth > 12:
        return value
    if isinstance(value, dict):
        return {
            k: ("[REDACTED]" if _SENSITIVE_KEY_RE.search(str(k)) else redact_sensitive(v, depth=depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive(v, depth=depth + 1) for v in value]
    if isinstance(value, str) and value.startswith(("sk-", "sk_live_", "sv_live_", "xoxb-", "ghp_")):
        return f"{value[:7]}...[REDACTED]"
    return value


# ── Sliding-Window Rate Limiter ──────────────────────────────────────────────

class SlidingWindowRateLimiter:
    """Lightweight in-memory per-client rate limiter for API protection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, list[float]] = {}

    def allow(self, key: str, limit_per_minute: int) -> tuple[bool, int]:
        if limit_per_minute <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            hits = [t for t in self._buckets.get(key, []) if t > cutoff]
            if len(hits) >= limit_per_minute:
                retry_after = max(1, int(60 - (now - hits[0])))
                self._buckets[key] = hits
                return False, retry_after
            hits.append(now)
            self._buckets[key] = hits
            return True, 0


rate_limiter = SlidingWindowRateLimiter()
