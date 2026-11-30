"""Admin authentication and request checks (PLAN.md §11).

* **Passwords** are argon2id hashes (``argon2-cffi`` defaults: 64 MiB, 3 passes),
  verified in a worker thread so a login never stalls the event loop. An unknown user
  is checked against a dummy hash, so response time does not reveal which usernames
  exist.
* **Sessions** are opaque: a random 256-bit id in an ``HttpOnly; SameSite=Strict``
  (and, by default, ``Secure``) cookie. Redis holds the session under the SHA-256 of
  the id, so a Redis dump contains no usable cookie. A session ends after
  ``admin_session_idle_seconds`` without use or ``admin_session_max_seconds`` in
  total; logout, or disabling the user, ends it at once.
* **Login throttling:** after 10 failures for a username, or 50 from one address,
  within 15 minutes, logins are refused with 429 until the window passes.
* **Mutations** (anything but GET, HEAD and OPTIONS) need, on top of the
  ``SameSite=Strict`` cookie: an ``Origin`` in ``admin_origins``, a JSON content type,
  and the ``X-Switchboard-CSRF: 1`` header. A cross-site form or ``fetch`` without
  CORS cannot produce all three.
"""

import asyncio
import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from redis.asyncio import Redis

SESSION_COOKIE = "sb_admin_session"
CSRF_HEADER = "x-switchboard-csrf"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_SESSION_PREFIX = "sb:admin:session:"
_USER_SESSIONS_PREFIX = "sb:admin:user-sessions:"
_FAIL_PREFIX = "sb:admin:login-fail:"
FAIL_WINDOW_S = 900
MAX_FAILS_PER_USER = 10
MAX_FAILS_PER_ADDRESS = 50

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


async def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant work whether or not the user exists (``password_hash`` None)."""

    def check() -> bool:
        try:
            return _hasher.verify(password_hash or _DUMMY_HASH, password)
        except VerificationError, InvalidHashError:
            return False

    ok = await asyncio.to_thread(check)
    return ok and password_hash is not None


def password_problem(password: str) -> str | None:
    if len(password) < 12:
        return "use at least 12 characters"
    if len(password) > 1024:
        return "use at most 1024 characters"
    return None


@dataclass(frozen=True, slots=True)
class Session:
    user_id: uuid.UUID
    username: str
    created_at: float


class Sessions:
    def __init__(self, redis: Redis, *, idle_seconds: int, max_seconds: int) -> None:
        self._redis = redis
        self._idle = idle_seconds
        self._max = max_seconds

    async def create(self, user_id: uuid.UUID, username: str) -> str:
        token = secrets.token_urlsafe(32)
        key = _session_key(token)
        now = time.time()
        user_set = _USER_SESSIONS_PREFIX + str(user_id)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping={"uid": str(user_id), "user": username, "created": repr(now)})
            pipe.expire(key, self._idle)
            pipe.sadd(user_set, key)
            pipe.expire(user_set, self._max)
            await pipe.execute()
        return token

    async def get(self, token: str) -> Session | None:
        """The session, refreshing its idle timeout; None if unknown or expired."""
        if not token or len(token) > 128:
            return None
        key = _session_key(token)
        raw = await self._redis.hgetall(key)
        if not raw:
            return None
        values = {_text(k): _text(v) for k, v in raw.items()}
        created = float(values.get("created", "0"))
        age = time.time() - created
        if age >= self._max:
            await self._redis.delete(key)
            return None
        await self._redis.expire(key, min(self._idle, int(self._max - age) + 1))
        return Session(uuid.UUID(values["uid"]), values["user"], created)

    async def end(self, token: str) -> None:
        await self._redis.delete(_session_key(token))

    async def end_all(self, user_id: uuid.UUID) -> int:
        """End every session of a user (disabled, or password changed)."""
        user_set = _USER_SESSIONS_PREFIX + str(user_id)
        keys = [_text(k) for k in await self._redis.smembers(user_set)]
        if keys:
            await self._redis.delete(*keys)
        await self._redis.delete(user_set)
        return len(keys)


class LoginThrottle:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def blocked(self, username: str, address: str | None) -> bool:
        keys = [_FAIL_PREFIX + "u:" + username]
        if address:
            keys.append(_FAIL_PREFIX + "a:" + address)
        counts = await self._redis.mget(keys)
        user_fails = int(counts[0] or 0)
        address_fails = int(counts[1] or 0) if address else 0
        return user_fails >= MAX_FAILS_PER_USER or address_fails >= MAX_FAILS_PER_ADDRESS

    async def failed(self, username: str, address: str | None) -> None:
        async with self._redis.pipeline(transaction=False) as pipe:
            for key in [_FAIL_PREFIX + "u:" + username] + (
                [_FAIL_PREFIX + "a:" + address] if address else []
            ):
                pipe.incr(key)
                pipe.expire(key, FAIL_WINDOW_S, nx=True)
            await pipe.execute()

    async def succeeded(self, username: str) -> None:
        await self._redis.delete(_FAIL_PREFIX + "u:" + username)


def csrf_problem(
    method: str, content_type: str | None, csrf: str | None, origin: str | None, allowed: list[str]
) -> str | None:
    """Why a state-changing request is refused, or None if it may proceed."""
    if method in SAFE_METHODS:
        return None
    if origin is None or origin.rstrip("/") not in {o.rstrip("/") for o in allowed}:
        return "origin not allowed"
    if csrf != "1":
        return f"missing {CSRF_HEADER} header"
    if content_type is None or content_type.split(";")[0].strip() != "application/json":
        return "content type must be application/json"
    return None


def _session_key(token: str) -> str:
    return _SESSION_PREFIX + hashlib.sha256(token.encode()).hexdigest()


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value
