"""
database.py — SQLite schema, connection management, and query helpers.

Why SQLite instead of PostgreSQL?
  SQLite is a single file, zero-config, zero-dependency database. For a proxy
  managing a few hundred API keys with low write concurrency, it's more than
  sufficient and dramatically simpler to operate on a VPS — no separate database
  process, no connection strings to manage, no backups beyond 'cp proxy.db'.

  aiosqlite wraps SQLite in a thread pool so we can await it from async code
  without blocking the event loop (same reason we used asyncio.to_thread()
  in the logging code last time — file I/O is blocking by nature).

Schema design:
  One table: api_keys.
  - We NEVER store the raw key, only its SHA-256 hash. If the DB is ever
    leaked, the hashes are useless without the raw key (which we only show once).
  - key_prefix stores the first 8 chars of the key so the admin can identify
    which key is which without storing the full value.
"""

import hashlib
import secrets
import aiosqlite
from pathlib import Path
from typing import Optional
from dataclasses import dataclass
from datetime import datetime

from app.config import get_settings


@dataclass
class ApiKey:
    id: int
    name: str
    key_prefix: str
    created_at: str
    last_used_at: Optional[str]
    request_count: int
    is_active: bool


async def _connect() -> aiosqlite.Connection:
    """Open a connection to the SQLite database, enabling WAL mode.

    WAL (Write-Ahead Logging) mode allows concurrent reads during writes,
    which is important since our proxy may handle many simultaneous requests
    all doing read queries while a write (usage counter update) is in flight.
    """
    settings = get_settings()
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(settings.db_path)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA foreign_keys=ON")
    return conn


async def init_db() -> None:
    """Create tables if they don't exist. Called once at startup."""
    async with await _connect() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS api_keys (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                name          TEXT    NOT NULL,
                key_hash      TEXT    NOT NULL UNIQUE,
                key_prefix    TEXT    NOT NULL,
                created_at    TEXT    NOT NULL DEFAULT (datetime('now')),
                last_used_at  TEXT,
                request_count INTEGER NOT NULL DEFAULT 0,
                is_active     INTEGER NOT NULL DEFAULT 1
            )
        """)
        await db.commit()


# ---------------------------------------------------------------------------
# Key generation helpers
# ---------------------------------------------------------------------------

def _generate_raw_key() -> str:
    """
    Generate a cryptographically random API key.

    Format: llmp_<64 hex chars>
    The 'llmp_' prefix makes keys identifiable in logs and config files.
    The 64 hex chars = 32 bytes = 256 bits of entropy.
    secrets.token_hex() uses os.urandom() — the OS's CSPRNG.
    """
    return f"llmp_{secrets.token_hex(32)}"


def _hash_key(raw_key: str) -> str:
    """SHA-256 hash of the raw key, stored in the database."""
    return hashlib.sha256(raw_key.encode()).hexdigest()


def _prefix_of(raw_key: str) -> str:
    """First 8 chars after 'llmp_' — shown in admin UI for identification."""
    return raw_key[5:13]   # skip "llmp_", take 8 chars


# ---------------------------------------------------------------------------
# CRUD operations
# ---------------------------------------------------------------------------

async def create_api_key(name: str) -> str:
    """
    Create a new API key, store its hash, and return the raw key.

    The raw key is returned ONCE here and never stored. The caller is
    responsible for showing it to the user and discarding it.
    """
    raw = _generate_raw_key()
    async with await _connect() as db:
        await db.execute(
            "INSERT INTO api_keys (name, key_hash, key_prefix) VALUES (?, ?, ?)",
            (name, _hash_key(raw), _prefix_of(raw)),
        )
        await db.commit()
    return raw


async def validate_api_key(raw_key: str) -> Optional[ApiKey]:
    """
    Look up a raw key by its hash. Returns None if invalid or inactive.
    Also atomically increments request_count and updates last_used_at.

    Why hash before lookup instead of a direct comparison?
    The hash is what's in the database. We never have the raw key in memory
    longer than one request — this keeps the DB breach impact minimal.
    """
    key_hash = _hash_key(raw_key)
    async with await _connect() as db:
        row = await db.execute_fetchall(
            "SELECT * FROM api_keys WHERE key_hash = ? AND is_active = 1",
            (key_hash,),
        )
        if not row:
            return None
        r = row[0]
        # Increment usage atomically
        await db.execute(
            """UPDATE api_keys
               SET request_count = request_count + 1,
                   last_used_at  = datetime('now')
               WHERE id = ?""",
            (r["id"],),
        )
        await db.commit()
        return ApiKey(
            id=r["id"],
            name=r["name"],
            key_prefix=r["key_prefix"],
            created_at=r["created_at"],
            last_used_at=r["last_used_at"],
            request_count=r["request_count"] + 1,
            is_active=bool(r["is_active"]),
        )


async def list_api_keys() -> list[ApiKey]:
    """Return all API keys (active and revoked) for the admin panel."""
    async with await _connect() as db:
        rows = await db.execute_fetchall(
            "SELECT * FROM api_keys ORDER BY created_at DESC"
        )
    return [
        ApiKey(
            id=r["id"], name=r["name"], key_prefix=r["key_prefix"],
            created_at=r["created_at"], last_used_at=r["last_used_at"],
            request_count=r["request_count"], is_active=bool(r["is_active"]),
        )
        for r in rows
    ]


async def revoke_api_key(key_id: int) -> bool:
    """Set is_active=0 for the given key. Returns True if a row was updated."""
    async with await _connect() as db:
        cursor = await db.execute(
            "UPDATE api_keys SET is_active = 0 WHERE id = ?", (key_id,)
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_api_key(key_id: int) -> bool:
    """Hard-delete a key record."""
    async with await _connect() as db:
        cursor = await db.execute(
            "DELETE FROM api_keys WHERE id = ?", (key_id,)
        )
        await db.commit()
        return cursor.rowcount > 0
