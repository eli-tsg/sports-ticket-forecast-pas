"""Загрузка конфигурации: config/config.yaml + переменные окружения (.env)."""
from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
_ENV_RE = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")


def _load_dotenv(path: Path) -> None:
    """Минимальная загрузка .env без внешних зависимостей (не перетирает уже заданные переменные)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def load_config(path: str | os.PathLike | None = None) -> dict:
    _load_dotenv(ROOT / ".env")
    cfg_path = Path(path or os.environ.get("PAS_CONFIG", ROOT / "config" / "config.yaml"))
    with open(cfg_path, encoding="utf-8") as fh:
        cfg = _expand(yaml.safe_load(fh))
    for key in ("landing", "stadiums"):
        p = Path(cfg["paths"][key])
        cfg["paths"][key] = p if p.is_absolute() else ROOT / p
    inbox = Path(cfg["sources"]["ticket_sales"]["inbox"])
    cfg["sources"]["ticket_sales"]["inbox"] = inbox if inbox.is_absolute() else ROOT / inbox
    snapshot = os.environ.get("PAS_SNAPSHOT_DIR")
    if snapshot:
        p = Path(snapshot)
        cfg["snapshot"] = p if p.is_absolute() else ROOT / p
        cfg["sources"]["open_meteo"]["enabled"] = False
    return cfg


def today() -> dt.date:
    """Текущая дата системы. PAS_TODAY позволяет воспроизводимо «перемотать» время в тестах."""
    forced = os.environ.get("PAS_TODAY")
    return dt.date.fromisoformat(forced) if forced else dt.date.today()
