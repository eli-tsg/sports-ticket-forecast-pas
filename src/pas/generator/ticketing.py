"""Эмулятор билетной системы клубов АПЛ (синтетический источник данных).

Реальные данные о продажах билетов клубов не публикуются, а персональные данные использовать
запрещено, поэтому продажи генерируются синтетически, но на основе реального календаря матчей
(football-data.co.uk), вместимости стадионов, банковских праздников и погоды. Спрос зависит от
популярности клуба, привлекательности соперника, дерби, дня недели, формы команды, стадии сезона
и погоды в день матча, так что у прогнозной модели есть реальные закономерности для обучения.

Эмулятор ведёт себя как внешняя система: раз в сутки выгружает файл sales_YYYY-MM-DD.csv с продажами
за этот день. Генерация детерминирована (seed + ключ матча) и не перезаписывает уже выгруженные файлы.
Небольшая доля записей намеренно «загрязняется» (дубли, отрицательные количества, пустые сектора,
опечатки в названиях клубов, ошибочные цены) — для проверки контроля качества на следующих этапах."""
from __future__ import annotations

import datetime as dt
import logging
import uuid
import zlib

import numpy as np
import pandas as pd

from .. import db
from ..config import today

log = logging.getLogger(__name__)

# названия клубов в билетной системе отличаются от football-data.co.uk (нужно разрешение сущностей)
OFFICIAL_NAMES = {
    "Arsenal": "Arsenal FC", "Aston Villa": "Aston Villa FC", "Bournemouth": "AFC Bournemouth",
    "Brentford": "Brentford FC", "Brighton": "Brighton & Hove Albion FC", "Burnley": "Burnley FC",
    "Chelsea": "Chelsea FC", "Crystal Palace": "Crystal Palace FC", "Everton": "Everton FC",
    "Fulham": "Fulham FC", "Ipswich": "Ipswich Town FC", "Leeds": "Leeds United FC",
    "Leicester": "Leicester City FC", "Liverpool": "Liverpool FC", "Luton": "Luton Town FC",
    "Man City": "Manchester City FC", "Man United": "Manchester United FC",
    "Newcastle": "Newcastle United FC", "Norwich": "Norwich City FC",
    "Nott'm Forest": "Nottingham Forest FC", "Sheffield United": "Sheffield United FC",
    "Southampton": "Southampton FC", "Sunderland": "Sunderland AFC",
    "Tottenham": "Tottenham Hotspur FC", "Watford": "Watford FC", "West Ham": "West Ham United FC",
    "Wolves": "Wolverhampton Wanderers FC",
}
CODES = {"Arsenal": "ARS", "Aston Villa": "AVL", "Bournemouth": "BOU", "Brentford": "BRE",
         "Brighton": "BHA", "Burnley": "BUR", "Chelsea": "CHE", "Crystal Palace": "CRY", "Everton": "EVE",
         "Fulham": "FUL", "Ipswich": "IPS", "Leeds": "LEE", "Leicester": "LEI", "Liverpool": "LIV",
         "Luton": "LUT", "Man City": "MCI", "Man United": "MUN", "Newcastle": "NEW", "Norwich": "NOR",
         "Nott'm Forest": "NFO", "Sheffield United": "SHU", "Southampton": "SOU", "Sunderland": "SUN",
         "Tottenham": "TOT", "Watford": "WAT", "West Ham": "WHU", "Wolves": "WOL"}
TYPOS = {"Manchester United FC": "Manchester Utd", "Tottenham Hotspur FC": "Spurs FC",
         "Wolverhampton Wanderers FC": "Wolves FC", "Brighton & Hove Albion FC": "Brighton FC"}
BIG_SIX = {"Arsenal", "Chelsea", "Liverpool", "Man City", "Man United", "Tottenham"}
# базовая заполняемость домашнего стадиона (популярность клуба)
BASE_FILL = {"Arsenal": 0.985, "Chelsea": 0.97, "Liverpool": 0.985, "Man City": 0.955,
             "Man United": 0.98, "Tottenham": 0.95, "Newcastle": 0.98, "West Ham": 0.96,
             "Brighton": 0.955, "Aston Villa": 0.955, "Everton": 0.94}
DEFAULT_FILL = 0.915
SECTORS = [("Main Stand", 0.45, 1.00), ("Home End", 0.37, 0.80), ("Family", 0.18, 0.60)]
AWAY_ALLOC = 3000
BASE_PRICE = 42.0          # базовая цена билета, GBP (сезон 2021/22)
INFLATION = 0.035          # ежегодный рост цен


def _seed(*parts) -> int:
    return zlib.crc32("|".join(map(str, parts)).encode())


def _parse_date(s):
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except (ValueError, TypeError):
            pass
    return None


def load_matches(conn) -> pd.DataFrame:
    """Календарь матчей: сыгранные (results) + предстоящие (fixtures)."""
    rows = []
    for table in ("raw.fd_results", "raw.fd_fixtures"):
        where = "" if table == "raw.fd_results" else """
            WHERE NOT EXISTS (SELECT FROM meta.ingest_state
                              WHERE source = 'football_data' AND state_key = 'fixtures:current')
               OR record_hash IN (SELECT record_hash FROM meta.fixture_snapshot)
        """
        for payload, in db.fetch_all(conn, f"SELECT payload FROM {table} {where} ORDER BY id"):
            d = _parse_date(payload.get("Date"))
            if d is None or not (payload.get("HomeTeam") and payload.get("AwayTeam")):
                continue
            rows.append({"season": d.year if d.month >= 7 else d.year - 1, "date": d, "time": payload.get("Time") or "15:00",
                         "home": payload["HomeTeam"], "away": payload["AwayTeam"],
                         "fthg": payload.get("FTHG"), "ftag": payload.get("FTAG")})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # результат приоритетнее записи календаря, последняя версия строки приоритетнее
    df["played"] = df["fthg"].fillna("").astype(str).str.len() > 0
    df = df.sort_values("played", kind="stable").drop_duplicates(["season", "home", "away"], keep="last")
    return df.sort_values(["date", "time", "home"]).reset_index(drop=True)


def _home_form(matches: pd.DataFrame) -> dict:
    """Очки команды в последних 5 матчах до текущего (0..15)."""
    pts: dict[str, list[int]] = {}
    form = {}
    for r in matches.itertuples():
        for team in (r.home, r.away):
            form[(r.date, team)] = sum(pts.get(team, [])[-5:])
        if r.played:
            hg, ag = int(float(r.fthg)), int(float(r.ftag))
            ph, pa = (3, 0) if hg > ag else (0, 3) if hg < ag else (1, 1)
            pts.setdefault(r.home, []).append(ph)
            pts.setdefault(r.away, []).append(pa)
    return form


def _capacity(stadiums: pd.DataFrame, team: str, d: dt.date):
    s = stadiums[(stadiums["team"] == team) & (stadiums["valid_from"] <= d)]
    if s.empty:
        return None, None
    row = s.sort_values("valid_from").iloc[-1]
    return int(row["capacity"]), row["city"]


def _weather_effect(weather: dict, team_loc: str | None, d: dt.date) -> float:
    w = weather.get((team_loc, d))
    if not w:
        return 0.0
    rain = w.get("precipitation_sum") or 0.0
    tmean = w.get("temperature_2m_mean")
    eff = -min(rain, 20) * 0.006
    if tmean is not None and tmean < 3:
        eff -= (3 - tmean) * 0.008
    return eff


def simulate(conn, cfg: dict, missing_dates: set[dt.date] | None = None) -> pd.DataFrame:
    """Полная таблица продаж по всем матчам (до выгрузки по дням)."""
    em = cfg["ticketing_emulator"]
    matches = load_matches(conn)
    if matches.empty:
        return pd.DataFrame()
    stadiums = pd.read_csv(cfg["paths"]["stadiums"])
    stadiums["valid_from"] = pd.to_datetime(stadiums["valid_from"]).dt.date
    holidays = {_d for (_d,) in db.fetch_all(conn, "SELECT DISTINCT holiday_date::date FROM raw.bank_holidays")}
    weather = {}
    for loc, d, payload in db.fetch_all(conn, """SELECT DISTINCT ON (location_key, obs_date)
                                                   location_key, obs_date, payload
                                                 FROM raw.weather_daily
                                                 ORDER BY location_key, obs_date, kind, issued_on DESC"""):
        weather[(loc, d)] = payload
    form = _home_form(matches)
    window = em["sales_window_days"]
    out = []
    for m in matches.itertuples():
        if missing_dates is not None and not any(
            m.date - dt.timedelta(days=offset) in missing_dates for offset in range(window + 1)
        ):
            continue
        cap, city = _capacity(stadiums, m.home, m.date)
        if cap is None:
            continue  # клуб не обслуживается билетной системой (нет в справочнике)
        _, away_city = _capacity(stadiums, m.away, m.date)
        rng = np.random.default_rng(_seed(em["seed"], m.date, m.home, m.away))
        st = stadiums[(stadiums["team"] == m.home) & (stadiums["valid_from"] <= m.date)].sort_values("valid_from").iloc[-1]
        loc = f"{st['latitude']:.4f},{st['longitude']:.4f}"
        season_idx = (m.date.year - 2021) + (1 if m.date.month >= 7 else 0) - 1
        weekday = m.date.weekday()
        hour = int(str(m.time)[:2]) if str(m.time)[:2].isdigit() else 15

        presale_fill = (BASE_FILL.get(m.home, DEFAULT_FILL)
                        + (0.025 if m.away in BIG_SIX else 0.0)
                        + (0.02 if away_city == city else 0.0)                 # дерби
                        + (0.015 if weekday >= 5 else -0.03 if hour >= 19 else 0.0)
                        + (0.02 if m.date in holidays else 0.0)
                        + (form.get((m.date, m.home), 7) - 7) * 0.004          # форма хозяев
                        + (0.01 if m.date.month in (4, 5) else 0.0)            # концовка сезона
                        - (0.025 if m.date.month in (12, 1) and weekday < 5 else 0.0)
                        + rng.normal(0, 0.012))
        walkup_fill = max(0.0, 0.03 + _weather_effect(weather, loc, m.date) + rng.normal(0, 0.006))
        fill = float(np.clip(presale_fill, 0.55, 0.985))
        home_cap = cap - AWAY_ALLOC
        presale = int(home_cap * fill)
        walkup = min(int(home_cap * walkup_fill), home_cap - presale)
        away_sold = int(AWAY_ALLOC * np.clip(0.78 + (0.12 if away_city == city else 0)
                                             + rng.normal(0, 0.05), 0.3, 1.0))
        price_cat = "A" if (m.away in BIG_SIX or away_city == city) else ("B" if m.home in BIG_SIX else "C")
        cat_mult = {"A": 1.35, "B": 1.1, "C": 1.0}[price_cat] * (1.25 if m.home in BIG_SIX else 1.0)
        base_price = BASE_PRICE * (1 + INFLATION) ** max(season_idx, 0) * cat_mult

        # кривая продаж: всплеск при открытии продаж + рост к дню матча
        days = np.arange(window, 0, -1)
        weights = np.exp(-days / 9.0)
        weights[0] += 0.9 * weights.sum() / 3
        weights /= weights.sum()
        daily_presale = rng.multinomial(presale, weights)
        dates = [m.date - dt.timedelta(days=int(k)) for k in days]
        code = lambda t: CODES.get(t, t[:3].upper())
        match_ref = f"{code(m.home)}-{m.date:%Y%m%d}-{code(m.away)}"
        match_dt = f"{m.date.isoformat()} {m.time}"
        base = {"match_ref": match_ref, "match_datetime": match_dt,
                "home_club": OFFICIAL_NAMES.get(m.home, m.home), "away_club": OFFICIAL_NAMES.get(m.away, m.away),
                "price_category": price_cat, "currency": "GBP"}

        def emit(sale_date, sector, channel, qty, price):
            if qty <= 0:
                return
            out.append({**base, "sale_date": sale_date, "sector": sector, "channel": channel,
                        "tickets": int(qty), "unit_price": round(price, 2),
                        "sale_id": str(uuid.uuid5(uuid.NAMESPACE_URL,
                                                  f"{m.home}|{m.away}|{match_dt}|{sale_date}|{sector}|{channel}"))})

        for sale_date, qty in zip(dates, daily_presale):
            split = rng.multinomial(qty, [s[1] for s in SECTORS])
            for (sector, _, pmult), q in zip(SECTORS, split):
                online = rng.binomial(q, 0.88)
                emit(sale_date, sector, "online", online, base_price * pmult)
                emit(sale_date, sector, "box_office", q - online, base_price * pmult)
        away_days = rng.multinomial(away_sold, weights)
        for sale_date, q in zip(dates, away_days):
            emit(sale_date, "Away", "online", q, base_price * 0.75)
        # продажи в день матча (зависят от погоды)
        split = rng.multinomial(walkup, [s[1] for s in SECTORS])
        for (sector, _, pmult), q in zip(SECTORS, split):
            emit(m.date, sector, "box_office", q, base_price * pmult)
    return pd.DataFrame(out)


def _dirty(df: pd.DataFrame, rate: float, rng) -> pd.DataFrame:
    """Намеренное загрязнение выгрузки для последующего контроля качества."""
    if df.empty or rate <= 0:
        return df
    df = df.copy()
    n = len(df)
    k = int(rng.poisson(n * rate))
    for _ in range(k):
        i = int(rng.integers(n))
        kind = rng.choice(["dup", "neg", "nosector", "typo", "price"])
        if kind == "dup":
            df = pd.concat([df, df.iloc[[i]]], ignore_index=True)
        elif kind == "neg":
            df.loc[i, "tickets"] = -abs(int(df.loc[i, "tickets"]))
        elif kind == "nosector":
            df.loc[i, "sector"] = ""
        elif kind == "typo":
            df.loc[i, "home_club"] = TYPOS.get(df.loc[i, "home_club"], df.loc[i, "home_club"].upper())
        else:
            df.loc[i, "unit_price"] = round(float(df.loc[i, "unit_price"]) * 100, 2)
    return df


def export_daily_files(conn, cfg: dict) -> dict:
    """Выгружает в inbox файлы за каждый завершённый день, которых там ещё нет."""
    em = cfg["ticketing_emulator"]
    inbox = cfg["sources"]["ticket_sales"]["inbox"]
    inbox.mkdir(parents=True, exist_ok=True)
    first = dt.date.fromisoformat(em["first_export_date"])
    last = today() - dt.timedelta(days=1)          # выгрузка за вчерашний день
    dates = (first + dt.timedelta(days=i) for i in range((last - first).days + 1))
    missing = {d for d in dates if not (inbox / f"sales_{d.isoformat()}.csv").exists()}
    sales = simulate(conn, cfg, missing)
    if sales.empty:
        log.info("Эмулятор билетной системы: новых файлов нет")
        return {"files_written": 0, "rows": 0}
    sales = sales[(sales["sale_date"] >= first) & (sales["sale_date"] <= last)]
    written, rows = 0, 0
    cols = ["sale_id", "export_date", "match_ref", "match_datetime", "home_club", "away_club",
            "sector", "price_category", "channel", "tickets", "unit_price", "currency"]
    for sale_date, chunk in sales.groupby("sale_date"):
        path = inbox / f"sales_{sale_date.isoformat()}.csv"
        if path.exists():
            continue  # уже выгружен — файлы билетной системы неизменяемы
        rng = np.random.default_rng(_seed(em["seed"], "dirty", sale_date))
        chunk = chunk.assign(export_date=sale_date.isoformat()).sort_values(["match_ref", "sector", "channel"])
        chunk = _dirty(chunk.reset_index(drop=True), em["dirty_rate"], rng)
        tmp = path.with_suffix(".tmp")
        chunk[cols].to_csv(tmp, index=False)
        tmp.rename(path)                            # атомарная запись: загрузчик не увидит полфайла
        written += 1
        rows += len(chunk)
    log.info("Эмулятор билетной системы: выгружено файлов %d, строк %d", written, rows)
    return {"files_written": written, "rows": rows}
