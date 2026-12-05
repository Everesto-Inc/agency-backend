"""Password hashing (bcrypt). bcrypt only uses the first 72 bytes, so longer
passwords are rejected at the API boundary instead of silently truncated."""
import asyncio
import secrets

import bcrypt

MAX_PASSWORD_BYTES = 72
_ROUNDS = 12

# Verified against when the user doesn't exist, so a login attempt costs the
# same either way and response timing doesn't reveal which emails are registered.
# Random per process: it must never match anything, and there is no fixed string to leak.
_DUMMY_HASH = bcrypt.hashpw(secrets.token_bytes(32), bcrypt.gensalt(_ROUNDS))


async def hash_password(password: str) -> str:
    # bcrypt is CPU-bound (~250ms); keep it off the event loop.
    hashed = await asyncio.to_thread(bcrypt.hashpw, password.encode(), bcrypt.gensalt(_ROUNDS))
    return hashed.decode()


async def verify_password(password: str, hashed: str | None) -> bool:
    """False for a wrong password, no account, or a stored value that is not a bcrypt hash (e.g. '!' on service
    accounts that must never log in) — always after the same bcrypt work, so timing doesn't tell them apart."""
    target = hashed.encode() if hashed else _DUMMY_HASH
    try:
        ok = await asyncio.to_thread(bcrypt.checkpw, password.encode(), target)
    except ValueError:                                   # not a bcrypt hash
        await asyncio.to_thread(bcrypt.checkpw, password.encode(), _DUMMY_HASH)
        return False
    return ok and hashed is not None
