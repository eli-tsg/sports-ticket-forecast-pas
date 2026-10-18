"""Журнал запусков и загрузок (meta.pipeline_run, meta.load_log)."""
from __future__ import annotations

import json
import logging
import os
import traceback
import uuid
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


def close_stale(conn) -> int:
    """Запуски, оставшиеся в статусе running после аварийного завершения процесса, помечаются
    как failed. Вызывается только под advisory-lock, т.е. когда других активных запусков нет."""
    msg = "процесс прерван аварийно (обнаружено при следующем запуске)"
    with conn.cursor() as cur:
        cur.execute("UPDATE meta.load_log SET status='failed', finished_at=now(), message=%s "
                    "WHERE status='running'", (msg,))
        n = cur.rowcount
        cur.execute("UPDATE meta.pipeline_run SET status='failed', finished_at=now(), message=%s "
                    "WHERE status='running'", (msg,))
    conn.commit()
    if n:
        log.warning("Помечено как прерванные загрузок: %d", n)
    return n


def start_run(conn, command: str) -> uuid.UUID:
    run_id = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute("INSERT INTO meta.pipeline_run (run_id, command, triggered_by) VALUES (%s, %s, %s)",
                    (str(run_id), command, os.environ.get("PAS_TRIGGER", "manual")))
    conn.commit()
    return run_id


def finish_run(conn, run_id, status: str, message: str | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE meta.pipeline_run SET finished_at = now(), status = %s, message = %s "
                    "WHERE run_id = %s", (status, message, str(run_id)))
    conn.commit()


@dataclass
class LoadStats:
    """Счётчики одной загрузки; заполняются загрузчиком источника."""
    rows_fetched: int = 0
    rows_inserted: int = 0
    rows_skipped: int = 0
    requests: int = 0
    retries: int = 0
    params: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    status: str | None = None   # загрузчик может явно выставить 'partial' / 'skipped'


class LoadJournal:
    """Контекстный менеджер: открывает запись в meta.load_log, по завершении фиксирует
    счётчики и статус. Ошибка одного источника не останавливает остальные."""

    def __init__(self, conn, run_id, source: str):
        self.conn, self.run_id, self.source = conn, run_id, source
        self.stats = LoadStats()
        self.load_id: int | None = None
        self.status = "running"

    def __enter__(self):
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO meta.load_log (run_id, source) VALUES (%s, %s) RETURNING load_id",
                        (str(self.run_id), self.source))
            self.load_id = cur.fetchone()[0]
        self.conn.commit()
        log.info("[%s] загрузка #%s начата", self.source, self.load_id)
        return self

    def __exit__(self, exc_type, exc, tb):
        s = self.stats
        if exc_type is None:
            self.status = s.status or ("partial" if s.warnings else "success")
            message = "; ".join(s.warnings)[:4000] or None
        else:
            self.conn.rollback()  # отменяем незавершённую транзакцию загрузчика
            self.status = "failed"
            message = f"{exc_type.__name__}: {exc}"[:4000]
            log.error("[%s] ошибка загрузки: %s\n%s", self.source, message,
                      "".join(traceback.format_tb(tb)[-3:]))
        with self.conn.cursor() as cur:
            cur.execute("""UPDATE meta.load_log
                           SET finished_at = now(), status = %s, rows_fetched = %s, rows_inserted = %s,
                               rows_skipped = %s, requests = %s, retries = %s, params = %s::jsonb,
                               message = %s
                           WHERE load_id = %s""",
                        (self.status, s.rows_fetched, s.rows_inserted, s.rows_skipped, s.requests,
                         s.retries, json.dumps(s.params, default=str, ensure_ascii=False), message,
                         self.load_id))
        self.conn.commit()
        log.info("[%s] загрузка #%s: %s (получено %s, новых %s, пропущено %s, запросов %s, повторов %s)",
                 self.source, self.load_id, self.status, s.rows_fetched, s.rows_inserted,
                 s.rows_skipped, s.requests, s.retries)
        return True  # подавляем исключение: сбой источника фиксируется в журнале
