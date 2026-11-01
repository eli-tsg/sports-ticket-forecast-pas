"""Источник 3: Open-Meteo — ежедневная погода по координатам стадионов (JSON REST API).

Архив: для каждой точки хранится водяной знак — последняя загруженная дата; следующий запуск
запрашивает только диапазон (водяной знак; сегодня − лаг архива].
Прогноз: для стадионов с предстоящими матчами сохраняется снимок прогноза на 16 дней
(issued_on = дата выпуска), повторный запуск в тот же день дублей не создаёт."""
from __future__ import annotations

import datetime as dt
import json
import logging

import pandas as pd

from .. import db
from ..config import today
from ..http import FatalHTTPError, RateLimited, ResilientClient, SourceUnavailable
from ..utils import record_hash

log = logging.getLogger(__name__)
SOURCE = "open_meteo"


def _parse_date(s: str) -> dt.date | None:
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except (ValueError, TypeError):
            continue
    return None


def active_locations(conn, cfg: dict, stats) -> dict[str, tuple[float, float]]:
    """Точки (lat, lon) стадионов команд, встречающихся в загруженных матчах."""
    teams = {r[0] for r in db.fetch_all(conn, "SELECT DISTINCT home_team FROM raw.fd_results "
                                              "UNION SELECT DISTINCT home_team FROM raw.fd_fixtures")}
    stadiums = pd.read_csv(cfg["paths"]["stadiums"], dtype={"team": str})
    known = set(stadiums["team"])
    unknown = sorted(t for t in teams if t and t not in known)
    if unknown:
        stats.warnings.append(f"нет в справочнике стадионов: {', '.join(unknown)}")
    locs = {}
    for r in stadiums[stadiums["team"].isin(teams)].itertuples():
        locs[f"{r.latitude:.4f},{r.longitude:.4f}"] = (r.latitude, r.longitude)
    return locs


def _rows_from_response(payload: dict, loc_key: str, kind: str, issued_on, load_id) -> list[tuple]:
    daily = payload.get("daily")
    if not daily or "time" not in daily:
        raise ValueError("в ответе Open-Meteo нет блока daily.time")
    rows = []
    for i, day in enumerate(daily["time"]):
        values = {k: v[i] for k, v in daily.items() if k != "time"}
        if all(v is None for v in values.values()):
            continue  # архив ещё не заполнен за этот день
        rows.append((loc_key, day, kind, issued_on, json.dumps(values),
                     record_hash(SOURCE, loc_key, day, kind, issued_on, values), load_id))
    return rows


def _insert(conn, rows) -> int:
    return db.insert_many(conn, "raw.weather_daily",
                          ["location_key", "obs_date", "kind", "issued_on", "payload", "record_hash", "load_id"],
                          rows, conflict="(record_hash) DO NOTHING")


def load(conn, cfg: dict, journal) -> None:
    src = cfg["sources"][SOURCE]
    stats = journal.stats
    client = ResilientClient({**cfg["http"], "max_retries": int(src["max_retries"])}, stats)
    locs = active_locations(conn, cfg, stats)
    archive_end = today() - dt.timedelta(days=src["archive_lag_days"])
    history_start = dt.date.fromisoformat(src["history_start"])
    stats.params = {"locations": len(locs), "archive_end": archive_end.isoformat()}
    failed = 0
    available = False

    # --- архив: только новые даты по каждой точке ---
    for loc_key, (lat, lon) in sorted(locs.items()):
        wm = db.get_state(conn, SOURCE, f"archive:{loc_key}")
        start = dt.date.fromisoformat(wm) + dt.timedelta(days=1) if wm else history_start
        if start > archive_end:
            available |= wm is not None
            continue
        params = {"latitude": lat, "longitude": lon, "start_date": start.isoformat(),
                  "end_date": archive_end.isoformat(), "daily": ",".join(src["daily_vars"]),
                  "timezone": src["timezone"]}
        try:
            payload = client.get(src["archive_url"], params).json()
        except RateLimited as exc:
            failed += 1
            stats.warnings.append(f"архив {loc_key}: {exc}. Остальные точки будут дозагружены при следующем запуске.")
            break
        except (SourceUnavailable, FatalHTTPError) as exc:
            failed += 1
            stats.warnings.append(f"архив {loc_key}: {exc}")
            continue  # остальные стадионы загружаем; водяной знак этой точки не сдвигается
        available = True
        rows = _rows_from_response(payload, loc_key, "archive", None, journal.load_id)
        stats.rows_fetched += len(rows)
        with db.transaction(conn):
            n = _insert(conn, rows)
            if rows:
                db.set_state(conn, SOURCE, f"archive:{loc_key}", max(r[1] for r in rows))
        stats.rows_inserted += n
        stats.rows_skipped += len(rows) - n

    # --- прогноз для стадионов с матчами в ближайшие forecast_days дней ---
    horizon = today() + dt.timedelta(days=src["forecast_days"])
    upcoming_teams = {t for (d, t) in db.fetch_all(conn, "SELECT match_date, home_team FROM raw.fd_fixtures")
                      if (md := _parse_date(d)) and today() <= md <= horizon}
    stadiums = pd.read_csv(cfg["paths"]["stadiums"])
    fc_locs = {f"{r.latitude:.4f},{r.longitude:.4f}": (r.latitude, r.longitude)
               for r in stadiums[stadiums["team"].isin(upcoming_teams)].itertuples()}
    for loc_key, (lat, lon) in sorted(fc_locs.items()):
        params = {"latitude": lat, "longitude": lon, "daily": ",".join(src["daily_vars"]),
                  "timezone": src["timezone"], "forecast_days": src["forecast_days"]}
        try:
            payload = client.get(src["forecast_url"], params).json()
        except RateLimited as exc:
            failed += 1
            stats.warnings.append(f"прогноз {loc_key}: {exc}. Остальные точки отложены.")
            break
        except (SourceUnavailable, FatalHTTPError) as exc:
            failed += 1
            stats.warnings.append(f"прогноз {loc_key}: {exc}")
            continue
        available = True
        rows = _rows_from_response(payload, loc_key, "forecast", today(), journal.load_id)
        stats.rows_fetched += len(rows)
        with db.transaction(conn):
            n = _insert(conn, rows)
        stats.rows_inserted += n
        stats.rows_skipped += len(rows) - n

    if failed and not available:
        raise SourceUnavailable("Open-Meteo недоступен ни для одной точки")
