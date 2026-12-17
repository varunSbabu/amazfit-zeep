"""Whose data the current tool call is for.

Locally there is one account, taken from the environment. The hosted server
has many, so it installs a source that works out the account from the
request being served. Once a source is installed there is no falling back to
the environment's account: a call it cannot attribute fails.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Session:
    client: Any
    zone: dt.tzinfo


_source: Callable[[], Session] | None = None


def install(source: Callable[[], Session] | None) -> None:
    global _source
    _source = source


def session() -> Session | None:
    return _source() if _source else None


def today() -> dt.date:
    """Today where the account holder is, not where the server is."""
    current = session()
    return dt.datetime.now(current.zone).date() if current else dt.date.today()
