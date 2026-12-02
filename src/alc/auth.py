"""Local-account passwords (argon2id). Single sign-on is a known open item."""

from __future__ import annotations

import asyncio

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()
# Verified against when the username is unknown, so both paths cost the same.
_DUMMY_HASH = _hasher.hash("alc-dummy-password-for-timing")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


# argon2 is CPU- and memory-heavy on purpose; at most this many hashes run at once.
HASH_SLOTS = 2


async def verify_password_async(
    password_hash: str | None, password: str, slots: asyncio.Semaphore
) -> bool:
    """verify_password off the event loop (a thread), at most `slots` at a time."""
    async with slots:
        return await asyncio.to_thread(verify_password, password_hash, password)


async def hash_password_async(password: str, slots: asyncio.Semaphore) -> str:
    async with slots:
        return await asyncio.to_thread(hash_password, password)
