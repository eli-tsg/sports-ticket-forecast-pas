"""Точка входа: python -m pas <команда>.

  migrate              применить миграции схемы БД
  ingest [-s SOURCE]   загрузить источники (по умолчанию все)
  emulate-tickets      выгрузить новые дневные файлы эмулятора билетной системы
  run                  полный цикл: migrate -> ingest справочники/матчи/погода -> emulate -> ingest продажи
  status               последние записи журнала загрузок
"""
from __future__ import annotations

import argparse
import logging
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
        if key and not cfg["sources"][key].get("enabled", True):
            log.info("[%s] источник отключён в конфигурации", name)
            continue
        with LoadJournal(conn, run_id, name) as j:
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
    parser.add_argument("command", choices=["migrate", "ingest", "emulate-tickets", "run", "status"])
    parser.add_argument("-s", "--source", action="append", choices=list(LOADERS),
                        help="источник для ingest (можно несколько раз)")
    parser.add_argument("-c", "--config", help="путь к config.yaml")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    conn = db.connect(cfg["database"]["url"])

    if args.command == "migrate":
        db.migrate(conn)
        return 0
    if args.command == "status":
        cmd_status(conn)
        return 0

    db.migrate(conn)
    if not db.try_lock(conn):
        log.error("Конвейер уже выполняется другим процессом — запуск отменён")
        return 2
    close_stale(conn)
    run_id = start_run(conn, " ".join(sys.argv[1:]) or args.command)
    statuses: list[str] = []
    try:
        if args.command == "ingest":
            statuses = run_loaders(conn, cfg, run_id, args.source or list(LOADERS))
        elif args.command == "emulate-tickets":
            ticketing.export_daily_files(conn, cfg)
            statuses = ["success"]
        elif args.command == "run":
            statuses = run_loaders(conn, cfg, run_id, ["stadiums", "bank_holidays", "football_data", "open_meteo"])
            ticketing.export_daily_files(conn, cfg)
            statuses += run_loaders(conn, cfg, run_id, ["ticket_sales"])
        status = overall(statuses)
        finish_run(conn, run_id, status)
    except Exception as exc:
        conn.rollback()
        finish_run(conn, run_id, "failed", f"{type(exc).__name__}: {exc}")
        raise
    finally:
        db.unlock(conn)
        conn.close()
    log.info("Запуск %s завершён со статусом %s", run_id, status)
    return 0 if status == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
