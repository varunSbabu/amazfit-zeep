"""Encrypted values and sign-in limits for the hosted server (remote.py)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import deque
from typing import Any

from Crypto.Cipher import AES

# Zepp locks an account after 10 bad passwords. Stop well short of that, so
# the sign-in page cannot lock someone else out or be used to guess for long.
ACCOUNT_FAILURES = 3
ACCOUNT_WINDOW = 3600
# And a ceiling across everyone. Counting per IP would trust a proxy header
# the caller can set.
TOTAL_FAILURES = 30
TOTAL_WINDOW = 900


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Vault:
    """Encrypts small JSON payloads. Each `kind` has its own key, so a value
    issued for one purpose never opens as another."""

    def __init__(self, secret: str) -> None:
        self._root = hmac.new(secret.encode(), b"zepp-mcp v2",
                              hashlib.sha256).digest()

    def _key(self, kind: str) -> bytes:
        return hmac.new(self._root, kind.encode(), hashlib.sha256).digest()

    def mac(self, kind: str, data: str) -> str:
        return b64(hmac.new(self._key(kind), data.encode(),
                            hashlib.sha256).digest())

    def seal(self, kind: str, payload: dict[str, Any]) -> str:
        nonce = secrets.token_bytes(12)
        cipher = AES.new(self._key(kind), AES.MODE_GCM, nonce=nonce)
        body, tag = cipher.encrypt_and_digest(
            json.dumps(payload, separators=(",", ":")).encode())
        return b64(nonce + tag + body)

    def open(self, kind: str, value: str) -> dict[str, Any] | None:
        """The payload, or None if it is altered, foreign or expired."""
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            if len(raw) < 29:
                return None
            cipher = AES.new(self._key(kind), AES.MODE_GCM, nonce=raw[:12])
            payload = json.loads(cipher.decrypt_and_verify(raw[28:], raw[12:28]))
        except ValueError:
            return None
        if "exp" in payload and payload["exp"] < time.time():
            return None
        return payload


class Throttle:
    """Counts bad sign-ins. An attempt is counted before it is made and
    given back if it was not a bad password, so parallel attempts cannot
    slip past the limit together."""

    def __init__(self) -> None:
        self._total: deque[float] = deque()
        self._accounts: dict[str, deque[float]] = {}

    @staticmethod
    def _trim(entries: deque[float], window: float) -> int:
        while entries and entries[0] < time.time() - window:
            entries.popleft()
        return len(entries)

    def reserve(self, account: str) -> float | None:
        for key in [k for k, v in self._accounts.items()
                    if not self._trim(v, ACCOUNT_WINDOW)]:
            del self._accounts[key]
        if (len(self._accounts.get(account, ())) >= ACCOUNT_FAILURES
                or self._trim(self._total, TOTAL_WINDOW) >= TOTAL_FAILURES):
            return None
        stamp = time.time()
        self._accounts.setdefault(account, deque()).append(stamp)
        self._total.append(stamp)
        return stamp

    def release(self, account: str, stamp: float) -> None:
        for entries in (self._total, self._accounts.get(account, deque())):
            if stamp in entries:
                entries.remove(stamp)
