"""Bounded maintenance for the core Mail SQLite database."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from sqlalchemy import bindparam, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .config import DatabaseSettings

_LOG = logging.getLogger(__name__)
RETENTION_BATCH_SIZE = 100
VACUUM_PAGES = 64

_PRUNABLE = """
    SELECT m.id FROM messages AS m
    WHERE m.created_ts < :scan_limit
      AND EXISTS (SELECT 1 FROM message_recipients AS r WHERE r.message_id = m.id)
      AND NOT EXISTS (
          SELECT 1 FROM message_recipients AS r WHERE r.message_id = m.id
          AND (r.read_ts IS NULL OR (m.ack_required = 1 AND r.ack_ts IS NULL))
      )
"""


async def _prune_read_messages(conn: AsyncConnection, cutoff: datetime) -> int:
    query = _PRUNABLE
    # Instance databases may have durable references to archived attachments.
    # Preserve those references along with their messages.
    if await conn.scalar(text(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='namespace_attachment_map'"
    )):
        query += " AND NOT EXISTS (SELECT 1 FROM namespace_attachment_map WHERE message_id = m.id)"
    if any(row[1] == "reply_to" for row in await conn.exec_driver_sql("PRAGMA table_info(messages)")):
        query += " AND NOT EXISTS (SELECT 1 FROM messages AS reply WHERE reply.reply_to = m.id)"

    # Allow a full day of timezone offsets on either side of the cutoff
    # while keeping an indexed bound on the canonical timestamp column.
    query += " AND julianday(m.created_ts) < julianday(:cutoff)"
    params = {
        "cutoff": cutoff.isoformat(),
        "scan_limit": (cutoff.date() + timedelta(days=2)).isoformat(),
    }
    candidates = (await conn.scalars(
        text(query + " ORDER BY m.created_ts, m.id LIMIT :batch"),
        {**params, "batch": RETENTION_BATCH_SIZE},
    )).all()
    await conn.rollback()
    if not candidates:
        return 0

    # The eligibility scan above holds no writer lock. Recheck the bounded
    # candidate set under the lock before touching any recipient or message.
    await conn.exec_driver_sql("BEGIN IMMEDIATE")
    eligible = (await conn.scalars(
        text(query + " AND m.id IN :ids").bindparams(bindparam("ids", expanding=True)),
        {**params, "ids": candidates},
    )).all()
    if eligible:
        for table, key in (("message_recipients", "message_id"), ("messages", "id")):
            await conn.execute(
                text(f"DELETE FROM {table} WHERE {key} IN :ids")
                .bindparams(bindparam("ids", expanding=True)),
                {"ids": eligible},
            )
    await conn.commit()
    return len(eligible)


async def maintain_database(engine: AsyncEngine, settings: DatabaseSettings) -> int:
    """Prune one eligible batch and reclaim at most VACUUM_PAGES free pages."""
    if engine.dialect.name != "sqlite":
        return 0
    deleted = 0
    try:
        async with engine.connect() as conn:
            busy_timeout = (await conn.exec_driver_sql("PRAGMA busy_timeout")).scalar_one()
            await conn.exec_driver_sql("PRAGMA busy_timeout=0")
            try:
                if settings.retention_read_days > 0:
                    now = datetime.now(timezone.utc).replace(microsecond=0)
                    cutoff = now - timedelta(days=min(settings.retention_read_days, now.toordinal() - 1))
                    deleted = await _prune_read_messages(conn, cutoff)
                if (
                    (await conn.exec_driver_sql("PRAGMA auto_vacuum")).scalar_one() == 2
                    and (await conn.exec_driver_sql("PRAGMA freelist_count")).scalar_one() > 0
                ):
                    # SQLite returns one row per page processed. Consume them
                    # through aiosqlite because this PRAGMA has no column metadata.
                    raw = (await conn.get_raw_connection()).driver_connection
                    async with raw.execute(f"PRAGMA incremental_vacuum({VACUUM_PAGES})") as cursor:
                        await cursor.fetchall()
                    await conn.commit()
            finally:
                await conn.rollback()
                await conn.exec_driver_sql(f"PRAGMA busy_timeout={busy_timeout}")
    except (OperationalError, sqlite3.OperationalError) as exc:
        original = exc.orig if isinstance(exc, OperationalError) else exc
        code = getattr(original, "sqlite_errorcode", 0) & 0xff
        if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        _LOG.debug("Mail database maintenance skipped due to SQLite lock contention")
    return deleted


async def run_database_maintenance(engine: AsyncEngine, settings: DatabaseSettings) -> None:
    while True:
        await asyncio.sleep(settings.maintenance_interval_seconds)
        try:
            await maintain_database(engine, settings)
        except Exception:
            _LOG.exception("Mail database maintenance failed")
