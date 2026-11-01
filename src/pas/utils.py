"""Вспомогательные функции: хэширование записей, сохранение исходных файлов в landing-зону."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pandas as pd

from .config import today


def record_hash(*parts) -> str:
    """Детерминированный хэш содержимого записи (ключ идемпотентности raw-слоя)."""
    payload = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save_landing(landing_dir: Path, source: str, name: str, data: bytes) -> Path:
    """Сохраняет неизменяемую копию полученного файла: landing/<source>/<YYYY-MM-DD>/<name>."""
    target = landing_dir / source / today().isoformat() / sha256_bytes(data)[:16]
    target.mkdir(parents=True, exist_ok=True)
    path = target / name
    if not path.exists():
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_bytes(data)
        temp.replace(path)
    return path


def read_csv_bytes(data: bytes) -> pd.DataFrame:
    """Чтение CSV с учётом особенностей football-data.co.uk: BOM, latin-1, пустые хвостовые колонки."""
    for enc in ("utf-8-sig", "latin-1"):
        try:
            df = pd.read_csv(io.BytesIO(data), encoding=enc, dtype=str, keep_default_na=False,
                             on_bad_lines="warn")
            break
        except UnicodeDecodeError:
            continue
    df = df.loc[:, [c for c in df.columns if c and not c.startswith("Unnamed")]]
    df.columns = [c.strip() for c in df.columns]
    # полностью пустые строки (встречаются в конце файлов) отбрасываем
    return df[(df != "").any(axis=1)].reset_index(drop=True)
