"""Потокобезопасный HTTP-клиент с пулом соединений, ретраями, прокси и per-host rate limiter."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from job_radar.config_schema import HttpConfig

logger = logging.getLogger(__name__)


class HttpClient:
    """Общий HTTP-клиент для всех источников и экспортеров."""

    def __init__(self, config: HttpConfig | None = None) -> None:
        self.config = config or HttpConfig()
        self._lock = threading.Lock()
        self._host_last_ts: dict[str, float] = {}
        self.session = self._build_session()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        retry = Retry(
            total=3,
            connect=3,
            read=2,
            status=3,
            backoff_factor=0.6,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "HEAD", "OPTIONS"}),
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(
            pool_connections=max(16, self.config.max_workers * 3),
            pool_maxsize=max(16, self.config.max_workers * 3),
            max_retries=retry,
        )
        session.mount("http://", adapter)
        session.mount("https://", adapter)

        proxy = self.config.resolve_proxy()
        if proxy:
            session.proxies.update({"http": proxy, "https": proxy})
            logger.debug("HttpClient: активирован прокси.")
        return session

    def _wait_for_host(self, url: str) -> None:
        delay = self.config.per_host_delay_sec
        if delay <= 0:
            return
        host = urlparse(url).netloc.lower()
        if not host:
            return
        sleep_for = 0.0
        with self._lock:
            now = time.monotonic()
            last = self._host_last_ts.get(host, 0.0)
            target = last + delay
            if target > now:
                sleep_for = target - now
                self._host_last_ts[host] = target
            else:
                self._host_last_ts[host] = now
        if sleep_for > 0:
            time.sleep(sleep_for)

    def build_headers(self, extra: dict[str, str] | None = None, browser: bool = False) -> dict[str, str]:
        ua = self.config.browser_user_agent if browser else self.config.user_agent
        headers = {
            "User-Agent": ua,
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if extra:
            headers.update(extra)
        return headers

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        browser: bool = False,
        timeout: int | None = None,
        respect_rate_limit: bool = True,
    ) -> requests.Response:
        if respect_rate_limit:
            self._wait_for_host(url)
        req_headers = self.build_headers(headers, browser=browser)
        resp = self.session.get(
            url,
            params=params,
            headers=req_headers,
            timeout=timeout or self.config.timeout_sec,
        )
        return resp

    def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        browser: bool = False,
        timeout: int | None = None,
    ) -> Any:
        resp = self.get(url, params=params, headers=headers, browser=browser, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def close(self) -> None:
        self.session.close()
