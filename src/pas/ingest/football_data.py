"""Источник 1: football-data.co.uk — результаты и календарь матчей АПЛ (CSV по HTTP).

Инкрементальность: для каждого сезона хранится sha256 последнего загруженного файла.
Закрытые сезоны повторно не скачиваются; файл текущего сезона скачивается, но в raw
попадают только новые/изменённые строки (уникальность по хэшу содержимого строки)."""
from __future__ import annotations

import datetime as dt
import json
import logging

from .. import db
from ..config import today
from ..http import FatalHTTPError, ResilientClient
from ..utils import read_csv_bytes, record_hash, save_landing, sha256_bytes

log = logging.getLogger(__name__)
SOURCE = "football_data"
REQUIRED_RESULTS = {"Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"}
REQUIRED_FIXTURES = {"Div", "Date", "HomeTeam", "AwayTeam"}


class SchemaDriftError(ValueError):
    """Во входном файле отсутствуют обязательные колонки."""


def season_closed(code: str) -> bool:
    end_year = 2000 + int(code[2:])
    return today() > dt.date(end_year, 6, 30)


def _check_columns(df, required: set, what: str) -> None:
    missing = required - set(df.columns)
    if missing:
        raise SchemaDriftError(f"{what}: нет обязательных колонок {sorted(missing)}")


def load(conn, cfg: dict, journal) -> None:
    src = cfg["sources"][SOURCE]
    stats = journal.stats
    client = ResilientClient(cfg["http"], stats)
    league = cfg["league_code"]
    snapshot = cfg.get("snapshot")
    stats.params = {"seasons": cfg["seasons"], "league": league, "snapshot": bool(snapshot)}

    def get_bytes(name, url):
        if snapshot:
            stats.requests += 1
            return (snapshot / "football_data" / name).read_bytes()
        return client.get(url).content

    # --- результаты по сезонам ---
    for season in cfg["seasons"]:
        state_key = f"results:{season}:sha256"
        prev_hash = db.get_state(conn, SOURCE, state_key)
        if prev_hash and season_closed(season) and not src["refresh_closed_seasons"]:
            log.info("[%s] сезон %s закрыт и уже загружен — пропуск", SOURCE, season)
            continue
        url = src["base_url"] + src["results_path"].format(season=season, league=league)
        try:
            content = get_bytes(f"{league}_{season}.csv", url)
        except (FatalHTTPError, FileNotFoundError) as exc:
            # файл будущего сезона ещё не опубликован — это не авария
            stats.warnings.append(f"сезон {season}: {exc}")
            continue
        file_hash = sha256_bytes(content)
        df = read_csv_bytes(content)
        stats.rows_fetched += len(df)
        if file_hash == prev_hash:
            stats.rows_skipped += len(df)
            continue
        try:
            _check_columns(df, REQUIRED_RESULTS, f"results {season}")
        except SchemaDriftError as exc:
            stats.warnings.append(str(exc))
            continue
        landing = save_landing(cfg["paths"]["landing"], SOURCE, f"{league}_{season}.csv", content)
        rows = []
        for rec in df.to_dict("records"):
            rows.append((season, rec["Date"], rec["HomeTeam"], rec["AwayTeam"],
                         json.dumps(rec, ensure_ascii=False), record_hash(SOURCE, season, rec),
                         url, str(landing), journal.load_id))
        with db.transaction(conn):
            n = db.insert_many(conn, "raw.fd_results",
                               ["season", "match_date", "home_team", "away_team", "payload",
                                "record_hash", "source_url", "landing_file", "load_id"], rows,
                               conflict="(record_hash) DO NOTHING")
            db.set_state(conn, SOURCE, state_key, file_hash)
        stats.rows_inserted += n
        stats.rows_skipped += len(rows) - n
        log.info("[%s] сезон %s: строк %d, новых %d", SOURCE, season, len(rows), n)

    # --- календарь предстоящих матчей ---
    url = src["base_url"] + src["fixtures_path"]
    content = get_bytes("fixtures.csv", url)
    df = read_csv_bytes(content)
    _check_columns(df, REQUIRED_FIXTURES, "fixtures")
    df = df[df["Div"] == league]
    stats.rows_fetched += len(df)
    file_hash = sha256_bytes(content)
    if (file_hash == db.get_state(conn, SOURCE, "fixtures:sha256")
            and db.get_state(conn, SOURCE, "fixtures:current")):
        stats.rows_skipped += len(df)
        return
    landing = save_landing(cfg["paths"]["landing"], SOURCE, "fixtures.csv", content)
    rows = [(rec["Date"], rec["HomeTeam"], rec["AwayTeam"], json.dumps(rec, ensure_ascii=False),
             record_hash(SOURCE, "fixtures", rec), url, str(landing), journal.load_id)
            for rec in df.to_dict("records")]
    with db.transaction(conn):
        n = db.insert_many(conn, "raw.fd_fixtures",
                           ["match_date", "home_team", "away_team", "payload", "record_hash",
                            "source_url", "landing_file", "load_id"], rows,
                           conflict="(record_hash) DO NOTHING")
        conn.execute("DELETE FROM meta.fixture_snapshot")
        db.insert_many(conn, "meta.fixture_snapshot", ["record_hash"], ((r[4],) for r in rows))
        db.set_state(conn, SOURCE, "fixtures:sha256", file_hash)
        db.set_state(conn, SOURCE, "fixtures:current", file_hash)
    stats.rows_inserted += n
    stats.rows_skipped += len(rows) - n
