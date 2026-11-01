
"""Публикация очищенных данных, проверок и прогноза в одной транзакции."""
from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from . import db
from .config import ROOT, today
from .generator.ticketing import OFFICIAL_NAMES, TYPOS

HORIZON = timedelta(days=7)
MODEL_NAMES = ("Медиана клуба", "Гребневая регрессия")
RULES = {
    "completeness": "Обязательные поля продажи",
    "type": "Даты, UUID, целое количество, десятичная цена",
    "domain": "Код сектора, канал и валюта GBP",
    "range": "Положительное количество, цена от 1 до 500 GBP, окно продаж",
    "reference": "Матч и действующая версия стадиона",
    "uniqueness": "Первый корректный экземпляр идентификатора продажи",
}


def _aliases():
    aliases = {name.lower(): name for name in OFFICIAL_NAMES}
    aliases.update({official.lower(): name for name, official in OFFICIAL_NAMES.items()})
    aliases.update({typo.lower(): aliases[official.lower()] for official, typo in TYPOS.items()})
    return aliases.items()


def _quality(conn, run_id, cfg, as_of):
    counts = dict(db.fetch_all(conn, "SELECT rule, count(*) FROM core.ticket_reject GROUP BY rule"))
    (total,), = db.fetch_all(conn, "SELECT count(*) FROM raw.ticket_sales")
    (last,), = db.fetch_all(conn, "SELECT max(sale_date) FROM core.ticket_sale WHERE sale_date < %s", (as_of,))
    max_age = cfg["analytics"]["max_sales_age_days"]
    age = (as_of - last).days if last else None
    missing, matches = db.fetch_all(conn, """
        SELECT count(*) FILTER (WHERE stadium_valid_from IS NULL), count(*)
        FROM core.matches
    """)[0]
    too_many, aggregated = db.fetch_all(conn, """
        SELECT count(*) FILTER (WHERE tickets > capacity), count(*) FROM mart.match_sales
    """)[0]
    rows = [(run_id, key, total, counts.get(key, 0), detail) for key, detail in RULES.items()]
    rows.extend([
        (run_id, "freshness", 1, int(age is None or age > max_age),
         f"Последняя корректная дата продажи: {last or 'нет данных'}. Порог: {max_age} сут."),
        (run_id, "stadium_coverage", matches, missing, "Матчи без действующей версии стадиона"),
        (run_id, "capacity", aggregated, too_many, "Матчи, где число билетов превышает вместимость"),
    ])
    db.insert_many(conn, "meta.quality_result", ["run_id", "rule", "checked", "issues", "detail"], rows)
    return bool(age is None or age > max_age or missing or too_many)


def _features(frame):
    return pd.DataFrame({
        "home": frame.home,
        "away": frame.away,
        "presale": frame.tickets_d7 / frame.capacity,
        "month": frame.match_date.map(lambda d: str(d.month)),
        "weekday": frame.match_date.map(lambda d: str(d.weekday())),
        "holiday": frame.is_holiday.astype(int),
    })


def _predict(train, target):
    if target.empty:
        return {}
    fill = train.tickets / train.capacity
    by_club = fill.groupby(train.home).median()
    baseline = target.home.map(by_club).fillna(fill.median()).to_numpy()
    transform = ColumnTransformer([
        ("categories", OneHotEncoder(handle_unknown="ignore"), ["home", "away", "month", "weekday"]),
        ("numeric", StandardScaler(), ["presale", "holiday"]),
    ])
    model = make_pipeline(transform, Ridge(alpha=4.0, solver="lsqr"))
    model.fit(_features(train), fill)
    ridge = model.predict(_features(target))
    cap = target.capacity.to_numpy()
    known = target.tickets_d7.to_numpy()
    return {name: np.rint(np.clip(values * cap, known, cap)).astype(int)
            for name, values in zip(MODEL_NAMES, (baseline, ridge))}


def _forecast(conn, cfg, as_of):
    rows = db.fetch_dicts(conn, "SELECT * FROM mart.match_sales ORDER BY match_date, match_id")
    frame = pd.DataFrame(rows)
    if frame.empty:
        return False
    frame["cutoff"] = frame.match_date - HORIZON
    eligible = frame[(frame.rows_d7 > 0) & (frame.tickets_d7 <= frame.capacity)]
    history = eligible[eligible.played & (eligible.match_date < as_of)
                       & (eligible.tickets <= eligible.capacity)]
    if history.empty:
        return False
    boundary = history.match_date.max() - timedelta(days=cfg["analytics"]["test_days"] - 1)
    test = history[history.match_date >= boundary]
    # Модель замораживается до первого D−7 теста. Цели обучения известны к этому моменту.
    train = history[history.match_date < test.cutoff.min()]
    if len(train) < 60 or len(test) < 20:
        return False

    results = _predict(train, test)
    actual = test.tickets.to_numpy()
    for name, predicted in results.items():
        error = predicted - actual
        metrics = (name, len(train), len(test), test.match_date.min(), test.match_date.max(),
                   float(np.abs(error).mean()), float(np.sqrt(np.square(error).mean())),
                   float(np.abs(error).sum() / actual.sum()))
        db.insert_many(conn, "mart.model_metrics",
                       ["model", "training_size", "test_size", "test_start", "test_end", "mae", "rmse", "wape"],
                       [metrics])
        _save_predictions(conn, name, "backtest", as_of, test, predicted)

    upcoming = eligible[~eligible.played & (eligible.match_date >= as_of) & (eligible.cutoff < as_of)]
    if not upcoming.empty:
        # Снимок продаж и обучающие цели соответствуют D−7 каждого матча.
        for cutoff, group in upcoming.groupby("cutoff"):
            known_history = history[history.match_date < cutoff]
            if len(known_history) < 60:
                continue
            for name, predicted in _predict(known_history, group).items():
                _save_predictions(conn, name, "upcoming", as_of, group, predicted)
    return True


def _save_predictions(conn, name, kind, as_of, frame, values):
    rows = ((m.match_id, name, kind, m.cutoff, as_of, int(value),
             int(m.tickets) if kind == "backtest" else None)
            for m, value in zip(frame.itertuples(), values))
    db.insert_many(conn, "mart.prediction",
                   ["match_id", "model", "evaluation", "cutoff", "as_of", "predicted", "actual"], rows)


def refresh(conn, cfg, run_id):
    as_of = today()
    with db.transaction(conn):
        with conn.cursor() as cur:
            cur.execute("CREATE TEMP TABLE analytics_settings (as_of date, window_days int) ON COMMIT DROP")
            cur.execute("INSERT INTO analytics_settings VALUES (%s, %s)",
                        (as_of, cfg["ticketing_emulator"]["sales_window_days"]))
            cur.execute("CREATE TEMP TABLE club_alias (alias text PRIMARY KEY, canonical text) ON COMMIT DROP")
        db.insert_many(conn, "club_alias", ["alias", "canonical"], _aliases())
        with conn.cursor() as cur:
            cur.execute((ROOT / "sql" / "refresh_analytics.sql").read_text(encoding="utf-8"))
        has_warnings = _quality(conn, run_id, cfg, as_of)
        has_models = _forecast(conn, cfg, as_of)
        conn.execute("""INSERT INTO mart.publication (as_of, run_id) VALUES (%s, %s)
                        ON CONFLICT (singleton) DO UPDATE
                        SET as_of = EXCLUDED.as_of, run_id = EXCLUDED.run_id""", (as_of, run_id))
    if not has_models:
        return "partial", "Витрина обновлена. Для валидации требуется минимум 60 обучающих и 20 тестовых матчей."
    if has_warnings:
        return "partial", "Проверки актуальности, покрытия справочником или вместимости выявили отклонения."
    return "success", None
