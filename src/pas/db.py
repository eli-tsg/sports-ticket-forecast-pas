"""Работа с PostgreSQL: подключение, пакетная вставка, применение миграций."""
from __future__ import annotations

import hashlib
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Sequence

import psycopg

from .config import ROOT

log = logging.getLogger(__name__)
MIGRATIONS_DIR = ROOT / "sql" / "migrations"
LOCK_ID = 7_340_2026  # ключ advisory-lock: запрещает параллельные запуски конвейера


def connect(url: str):
    return psycopg.connect(url)


@contextmanager
def transaction(conn):
    """Явная транзакция: при исключении откатываем всё, что успели записать."""
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def insert_many(conn, table: str, columns: Sequence[str], rows: Iterable[Sequence],
                conflict: str = "DO NOTHING", batch_size: int = 500) -> int:
    """Пакетная вставка multi-row VALUES с ON CONFLICT. Возвращает число реально вставленных строк."""
    cols = ", ".join(columns)
    placeholder = "(" + ", ".join(["%s"] * len(columns)) + ")"
    inserted = 0
    batch: list = []

    def flush():
        nonlocal inserted, batch
        if not batch:
            return
        sql = (f"INSERT INTO {table} ({cols}) VALUES "
               + ", ".join([placeholder] * len(batch))
               + f" ON CONFLICT {conflict}")
        params = [v for row in batch for v in row]
        with conn.cursor() as cur:
            cur.execute(sql, params)
            inserted += max(cur.rowcount, 0)
        batch = []

    for row in rows:
        batch.append(tuple(row))
        if len(batch) >= batch_size:
            flush()
    flush()
    return inserted


def fetch_all(conn, sql: str, params=None) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_dicts(conn, sql: str, params=None) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        names = [c.name for c in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def migrate(conn) -> list[str]:
    """Применяет новые SQL-миграции по порядку номеров. Контрольная сумма уже применённой
    миграции не должна меняться — изменение схемы оформляется новой миграцией."""
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS meta")
        cur.execute("""CREATE TABLE IF NOT EXISTS meta.schema_migrations (
                         version    text PRIMARY KEY,
                         checksum   text NOT NULL,
                         applied_at timestamptz NOT NULL DEFAULT now())""")
        cur.execute("SELECT version, checksum FROM meta.schema_migrations")
        applied = dict(cur.fetchall())
    conn.commit()

    done = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        # окончания строк нормализуются: на Windows git может хранить файлы с CRLF
        checksum = hashlib.sha256(sql.replace("\r\n", "\n").encode()).hexdigest()
        version = path.stem
        if version in applied:
            if applied[version] != checksum:
                raise RuntimeError(f"Миграция {version} изменена после применения — создайте новую миграцию")
            continue
        with transaction(conn):
            with conn.cursor() as cur:
                cur.execute(sql)
                cur.execute("INSERT INTO meta.schema_migrations (version, checksum) VALUES (%s, %s)",
                            (version, checksum))
        log.info("Применена миграция %s", version)
        done.append(version)
    return done


def try_lock(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,))
        ok = cur.fetchone()[0]
    conn.commit()
    return ok


def unlock(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    conn.commit()


def get_state(conn, source: str, key: str) -> str | None:
    rows = fetch_all(conn, "SELECT state_value FROM meta.ingest_state WHERE source=%s AND state_key=%s",
                     (source, key))
    return rows[0][0] if rows else None


def set_state(conn, source: str, key: str, value: str) -> None:
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO meta.ingest_state (source, state_key, state_value, updated_at)
                       VALUES (%s, %s, %s, now())
                       ON CONFLICT (source, state_key)
                       DO UPDATE SET state_value = EXCLUDED.state_value, updated_at = now()""",
                    (source, key, value))
