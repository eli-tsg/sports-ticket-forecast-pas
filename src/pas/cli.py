"""Точка входа: python -m pas <команда>.

  migrate              применить миграции схемы БД
  ingest [-s SOURCE]   загрузить источники (по умолчанию все)
  emulate-tickets      выгрузить новые дневные файлы эмулятора билетной системы
  run                  загрузка, обработка, проверки и прогноз
  refresh              пересчитать витрины и прогноз из raw
  serve                запустить аналитические панели
  status               последние записи журнала загрузок
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

from . import db
from .config import load_config
from .generator import ticketing
from .ingest import football_data, reference, ticket_sales, weather
from .journal import LoadJournal, close_stale, finish_run, start_run

log = logging.getLogger("pas")

LOADERS = {
    "stadiums": reference.load_stadiums,
    "bank_holidays": reference.load_bank_holidays,
    "football_data": football_data.load,
    "open_meteo": weather.load,
    "ticket_sales": ticket_sales.load,
}
SOURCE_ENABLED_KEY = {"football_data": "football_data", "open_meteo": "open_meteo",
                      "bank_holidays": "bank_holidays", "ticket_sales": "ticket_sales"}


def run_loaders(conn, cfg, run_id, names) -> list[str]:
    statuses = []
    for name in names:
        key = SOURCE_ENABLED_KEY.get(name)
        with LoadJournal(conn, run_id, name) as j:
            if key and not cfg["sources"][key].get("enabled", True):
                j.stats.status = "skipped"
                j.stats.warnings.append("Отключено для автономного среза." if cfg.get("snapshot")
                                        else "Источник отключён в конфигурации.")
            else:
                LOADERS[name](conn, cfg, j)
        statuses.append(j.status)
    return statuses


def overall(statuses) -> str:
    if statuses and all(s == "failed" for s in statuses):
        return "failed"
    return "success" if all(s in ("success", "skipped") for s in statuses) else "partial"


def cmd_status(conn) -> None:
    rows = db.fetch_all(conn, """SELECT load_id, source, to_char(started_at, 'YYYY-MM-DD HH24:MI:SS'),
                                        status, rows_fetched, rows_inserted, rows_skipped, requests, retries,
                                        coalesce(left(message, 60), '')
                                 FROM meta.load_log ORDER BY load_id DESC LIMIT 15""")
    hdr = ("id", "source", "started", "status", "fetched", "new", "skipped", "req", "retry", "message")
    print(" | ".join(hdr))
    for r in rows:
        print(" | ".join(str(x) for x in r))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="pas", description="Прогнозно-аналитическая система: посещаемость АПЛ")
    parser.add_argument("command", choices=["migrate", "ingest", "emulate-tickets", "run", "refresh", "status", "serve"])
    parser.add_argument("-s", "--source", action="append", choices=list(LOADERS),
                        help="источник для ingest (можно несколько раз)")
    parser.add_argument("-c", "--config", help="путь к config.yaml")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if args.command == "serve":
        from .dashboard import create_app

        create_app(cfg).run(host=os.environ.get("PAS_WEB_HOST", "127.0.0.1"), port=8050)
        return 0

    conn = db.connect(cfg["database"]["url"])

    if args.command == "status":
        with conn:
            cmd_status(conn)
        return 0

    if not db.try_lock(conn):
        conn.close()
        log.error("Конвейер уже выполняется другим процессом — запуск отменён")
        return 2
    run_id = None
    statuses: list[str] = []
    message = None
    try:
        db.migrate(conn)
        if args.command == "migrate":
            return 0
        close_stale(conn)
        run_id = start_run(conn, " ".join(sys.argv[1:]) or args.command)
        if args.command == "ingest":
            statuses = run_loaders(conn, cfg, run_id, args.source or list(LOADERS))
        elif args.command == "emulate-tickets":
            ticketing.export_daily_files(conn, cfg)
            statuses = ["success"]
        elif args.command == "run":
            statuses = run_loaders(conn, cfg, run_id, ["stadiums", "bank_holidays", "football_data", "open_meteo"])
            if cfg["sources"]["ticket_sales"].get("enabled", True):
                ticketing.export_daily_files(conn, cfg)
            statuses += run_loaders(conn, cfg, run_id, ["ticket_sales"])
        if args.command in ("run", "refresh"):
            from .analytics import refresh

            analytics_status, message = refresh(conn, cfg, run_id)
            statuses.append(analytics_status)
        status = overall(statuses)
        finish_run(conn, run_id, status, message)
    except Exception as exc:
        conn.rollback()
        if run_id is not None:
            finish_run(conn, run_id, "failed", f"{type(exc).__name__}: {exc}")
        raise
    finally:
        db.unlock(conn)
        conn.close()
    log.info("Запуск %s завершён со статусом %s", run_id, status)
    return 0 if status == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
