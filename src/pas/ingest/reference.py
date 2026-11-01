"""Справочник стадионов (ручной источник config/stadiums.csv) и банковские праздники (gov.uk JSON)."""
from __future__ import annotations

import json
import logging

import pandas as pd

from .. import db
from ..http import ResilientClient
from ..utils import record_hash, save_landing, sha256_bytes

log = logging.getLogger(__name__)


def load_stadiums(conn, cfg: dict, journal) -> None:
    stats = journal.stats
    path = cfg["paths"]["stadiums"]
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    stats.requests = 1
    stats.rows_fetched = len(df)
    stats.params = {"file": str(path)}
    rows = [(json.dumps(r, ensure_ascii=False), record_hash("stadiums", r), journal.load_id)
            for r in df.to_dict("records")]
    with db.transaction(conn):
        n = db.insert_many(conn, "raw.stadiums", ["payload", "record_hash", "load_id"], rows,
                           conflict="(record_hash) DO NOTHING")
    stats.rows_inserted, stats.rows_skipped = n, len(rows) - n


def load_bank_holidays(conn, cfg: dict, journal) -> None:
    src = cfg["sources"]["bank_holidays"]
    stats = journal.stats
    stats.params = {"division": src["division"]}
    client = ResilientClient(cfg["http"], stats)
    snapshot = cfg.get("snapshot")
    if snapshot:
        content = (snapshot / "bank-holidays.json").read_bytes()
        stats.requests += 1
        stats.params["snapshot"] = True
    else:
        content = client.get(src["url"]).content
    file_hash = sha256_bytes(content)
    data = json.loads(content)
    if src["division"] not in data or "events" not in data[src["division"]]:
        raise ValueError(f"В ответе нет раздела {src['division']}.events — изменился формат источника")
    events = data[src["division"]]["events"]
    stats.rows_fetched = len(events)
    if file_hash == db.get_state(conn, "bank_holidays", "sha256"):
        stats.rows_skipped = len(events)
        return
    save_landing(cfg["paths"]["landing"], "bank_holidays", "bank-holidays.json", content)
    rows = [(src["division"], e.get("date"), e.get("title"), json.dumps(e, ensure_ascii=False),
             record_hash("bank_holidays", src["division"], e), journal.load_id) for e in events]
    with db.transaction(conn):
        n = db.insert_many(conn, "raw.bank_holidays",
                           ["division", "holiday_date", "title", "payload", "record_hash", "load_id"],
                           rows, conflict="(record_hash) DO NOTHING")
        db.set_state(conn, "bank_holidays", "sha256", file_hash)
    stats.rows_inserted, stats.rows_skipped = n, len(rows) - n
