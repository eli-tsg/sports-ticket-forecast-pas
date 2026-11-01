"""Отказоустойчивый HTTP-клиент: таймауты, повторные попытки с экспоненциальной задержкой,
учёт заголовка Retry-After при ответе 429, ограничение частоты запросов к хосту."""
from __future__ import annotations

import logging
import random
import time
from urllib.parse import urlparse

import requests

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class SourceUnavailable(RuntimeError):
    """Источник недоступен после исчерпания всех попыток."""


class RateLimited(SourceUnavailable):
    """Повторы запроса не сняли ограничение частоты."""


class FatalHTTPError(RuntimeError):
    """Ошибка, которую бессмысленно повторять (404, 400, 401 ...)."""


class ResilientClient:
    def __init__(self, cfg: dict, stats=None):
        self.timeout = cfg["timeout_sec"]
        self.max_retries = cfg["max_retries"]
        self.backoff_base = cfg["backoff_base_sec"]
        self.backoff_max = cfg["backoff_max_sec"]
        self.min_interval = cfg["min_interval_sec"]
        self.session = requests.Session()
        self.session.headers["User-Agent"] = cfg["user_agent"]
        self.stats = stats              # LoadStats текущей загрузки (счётчики запросов/повторов)
        self._last_call: dict[str, float] = {}

    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        wait = self.min_interval - (time.monotonic() - self._last_call.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        self._last_call[host] = time.monotonic()

    def _delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), self.backoff_max)
            except ValueError:
                pass
        return min(self.backoff_base * 2 ** attempt, self.backoff_max) + random.uniform(0, 0.5)

    def get(self, url: str, params: dict | None = None) -> requests.Response:
        last_error = None
        status = None
        for attempt in range(self.max_retries + 1):
            status = None
            self._throttle(url)
            if self.stats is not None:
                self.stats.requests += 1
                if attempt:
                    self.stats.retries += 1
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error, retry_after = f"{type(exc).__name__}: {exc}", None
            else:
                if resp.status_code == 200:
                    return resp
                if resp.status_code not in RETRYABLE_STATUS:
                    raise FatalHTTPError(f"HTTP {resp.status_code} для {resp.url}")
                status = resp.status_code
                last_error, retry_after = f"HTTP {status}", resp.headers.get("Retry-After")
            if attempt < self.max_retries:
                delay = self._delay(attempt, retry_after)
                log.warning("Запрос %s не удался (%s), попытка %d/%d через %.1f с",
                            url, last_error, attempt + 1, self.max_retries, delay)
                time.sleep(delay)
        error = RateLimited if status == 429 else SourceUnavailable
        raise error(f"{url}: {last_error} после {self.max_retries + 1} попыток")
