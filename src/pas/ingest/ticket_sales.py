"""Источник 2: билетная система клубов — ежедневные CSV-выгрузки продаж в каталог inbox.

Инкрементальность и идемпотентность: каждый файл регистрируется в meta.file_registry по sha256;
уже загруженный файл повторно не читается. Строки raw.ticket_sales уникальны по (sha256, № строки),
поэтому даже аварийно прерванная и перезапущенная загрузка не создаёт дублей.
Файл с нарушенной структурой не загружается и не регистрируется (будет повторно проверен
при следующем запуске), информация о нём попадает в журнал загрузок."""
from __future__ import annotations

import io
import logging

import pandas as pd

from .. import db
from ..utils import sha256_bytes

log = logging.getLogger(__name__)
SOURCE = "ticket_sales"
COLUMNS = ["sale_id", "export_date", "match_ref", "match_datetime", "home_club", "away_club",
           "sector", "price_category", "channel", "tickets", "unit_price", "currency"]


def load(conn, cfg: dict, journal) -> None:
    src = cfg["sources"][SOURCE]
    stats = journal.stats
    inbox = src["inbox"]
    files = sorted(inbox.glob(src["file_pattern"])) if inbox.exists() else []
    registered = {r[0] for r in db.fetch_all(conn, "SELECT sha256 FROM meta.file_registry WHERE source=%s",
                                             (SOURCE,))}
    stats.params = {"inbox": str(inbox), "files_in_inbox": len(files)}
    new_files = 0
    for path in files:
        try:
            data = path.read_bytes()
            digest = sha256_bytes(data)
            if digest in registered:
                continue
            stats.requests += 1
            df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False)
        except (OSError, UnicodeError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
            stats.warnings.append(f"{path.name}: не читается ({exc})")
            continue
        missing = set(COLUMNS) - set(df.columns)
        if missing:
            stats.warnings.append(f"{path.name}: нет колонок {sorted(missing)}")
            continue
        stats.rows_fetched += len(df)
        rows = ([digest, i + 2] + [rec[c] for c in COLUMNS] + [path.name, journal.load_id]
                for i, rec in enumerate(df[COLUMNS].to_dict("records")))
        with db.transaction(conn):
            n = db.insert_many(conn, "raw.ticket_sales",
                               ["file_sha256", "line_no"] + COLUMNS + ["file_name", "load_id"], rows,
                               conflict="(file_sha256, line_no) DO NOTHING", batch_size=1000)
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO meta.file_registry (source, sha256, file_name, size_bytes,
                                                               rows_in_file, load_id)
                               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                            (SOURCE, digest, path.name, len(data), len(df), journal.load_id))
        registered.add(digest)
        new_files += 1
        stats.rows_inserted += n
        stats.rows_skipped += len(df) - n
    stats.params["new_files"] = new_files
    if not files:
        stats.status = "skipped"
        stats.warnings.append("каталог выгрузок пуст")
