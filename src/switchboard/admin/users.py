"""Admin users: created from the CLI (``switchboard create-admin``), never over the API."""

import uuid

import asyncpg

from switchboard.admin.security import hash_password, password_problem
from switchboard.auth.manage import ManageError

type Conn = asyncpg.Connection[asyncpg.Record] | asyncpg.Pool[asyncpg.Record]


async def create_admin(conn: Conn, username: str, password: str) -> uuid.UUID:
    username = username.strip().lower()
    if (problem := password_problem(password)) is not None:
        raise ManageError(f"password rejected: {problem}")
    user_id = uuid.uuid7()
    try:
        await conn.execute(
            "INSERT INTO admin_users (id, username, password_hash) VALUES ($1, $2, $3)",
            user_id,
            username,
            hash_password(password),
        )
    except asyncpg.UniqueViolationError:
        raise ManageError(f"an admin named {username!r} already exists") from None
    except asyncpg.CheckViolationError:
        raise ManageError(
            "usernames are 2-63 characters: lowercase letters, digits, '.', '_', '-'"
        ) from None
    await conn.execute(
        "INSERT INTO audit_log (actor, action, target) VALUES ('cli', 'admin.create', $1)",
        username,
    )
    return user_id


async def ensure_admin(conn: Conn, username: str, password: str) -> bool:
    """Create the admin if missing; an existing one keeps its password. True if created."""
    exists = await conn.fetchval(
        "SELECT 1 FROM admin_users WHERE username = $1", username.strip().lower()
    )
    if exists:
        return False
    await create_admin(conn, username, password)
    return True
