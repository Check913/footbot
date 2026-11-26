# -*- coding: utf-8 -*-
"""Couche HTTP resilient : rotation d'User-Agents, en-tetes realistes,
rate-limit par hote, retries avec backoff exponentiel (+ Retry-After),
cache TTL persistant (SQLite kv), respect optionnel de robots.txt,
et suivi de sante par source."""
import gzip
import hashlib
import io
import random
import threading
import time
import urllib.robotparser
from dataclasses import dataclass
from typing import Optional

import requests

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36 Edg/123.0.0.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 OPR/108.0.0.0",
]

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


@dataclass
class FetchResult:
    status: int
    text: str
    url: str
    from_cache: bool = False
    elapsed: float = 0.0

    def json(self):
        import json
        return json.loads(self.text)


class Fetcher:
    def __init__(self, cfg, db, logger, source_name: str = "generic"):
        self.cfg = cfg
        self.db = db
        self.log = logger
        self.source_name = source_name
        self.timeout = float(cfg.get("http.timeout_s", 25))
        self.retries = int(cfg.get("http.retries", 4))
        self.backoff = float(cfg.get("http.backoff_base_s", 1.8))
        self.min_interval = float(cfg.get("http.per_host_min_interval_s", 2.2))
        self.session = requests.Session()
        self._host_locks = {}
        self._last_req = {}
        self._robots_cache = {}
        self._lock = threading.Lock()

    # ---------- utilitaires ----------
    def _host(self, url: str) -> str:
        from urllib.parse import urlparse
        return urlparse(url).netloc

    def _pace(self, host: str):
        with self._lock:
            lock = self._host_locks.setdefault(host, threading.Lock())
        with lock:
            now = time.time()
            last = self._last_req.get(host, 0.0)
            wait = self.min_interval - (now - last)
            if wait > 0:
                time.sleep(wait + random.uniform(0.05, 0.35))
            self._last_req[host] = time.time()

    def _cache_key(self, url: str) -> str:
        return "httpcache:" + hashlib.sha256(url.encode()).hexdigest()

    def _cache_get(self, url: str, ttl: int) -> Optional[FetchResult]:
        if ttl <= 0:
            return None
        rec = self.db.kv_get(self._cache_key(url))
        if not rec:
            return None
        if rec.get("expires", 0) < time.time():
            return None
        return FetchResult(status=rec.get("status", 200), text=rec.get("body", ""),
                           url=url, from_cache=True)

    def _cache_put(self, url: str, res: FetchResult, ttl: int) -> None:
        if ttl <= 0:
            return
        self.db.kv_set(self._cache_key(url), {
            "expires": time.time() + ttl, "status": res.status,
            "body": res.text[:3_000_000]})

    def robots_allowed(self, url: str, ua: str = "*") -> bool:
        host = self._host(url)
        if host in self._robots_cache:
            return self._robots_cache[host]
        rp = urllib.robotparser.RobotFileParser()
        allowed = True
        try:
            robots_url = f"https://{host}/robots.txt"
            r = self.session.get(robots_url, timeout=self.timeout)
            if r.status_code == 200 and r.text.strip():
                rp.parse(r.text.splitlines())
                allowed = rp.can_fetch(ua, url)
            elif r.status_code == 404:
                allowed = True
            else:
                # 403/5xx sur robots.txt : on reste prudent mais fonctionnel (alerte log)
                self.log.warning("robots.txt inaccessible (%s) pour %s : autorise par defaut",
                                 r.status_code, host)
                allowed = True
        except Exception as e:
            self.log.warning("robots.txt erreur (%s) pour %s : autorise par defaut", e, host)
            allowed = True
        self._robots_cache[host] = allowed
        return allowed

    # ---------- coeur ----------
    def get(self, url: str, *, kind: str = "generic", headers: Optional[dict] = None,
            ttl: Optional[int] = None, respect_robots: bool = None) -> Optional[FetchResult]:
        """GET avec cache/retries/backoff. Retourne None si echec definitif."""
        if ttl is None:
            ttl = int(self.cfg.get(f"http.ttl.{kind}", 1800))
        cached = self._cache_get(url, ttl)
        if cached is not None:
            return cached
        if respect_robots is None:
            respect_robots = bool(self.cfg.get("http.respect_robots", True))
        if respect_robots and not self.robots_allowed(url):
            self.log.warning("robots.txt interdit : %s (source=%s)", url, self.source_name)
            self.db.record_health(self.source_name, False, "robots_disallow")
            return None

        hdrs = {"User-Agent": random.choice(USER_AGENTS),
                "Accept": "*/*",
                "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.7",
                "Accept-Encoding": "gzip, deflate"}
        if headers:
            hdrs.update(headers)
        host = self._host(url)
        last_err = ""
        for attempt in range(self.retries + 1):
            try:
                self._pace(host)
                t0 = time.time()
                r = self.session.get(url, headers=hdrs, timeout=self.timeout)
                elapsed = time.time() - t0
                if r.status_code == 200:
                    # Decodage explicite UTF-8 : requests retombe sinon sur latin-1
                    # quand le serveur n'envoie pas de charset (BOM mojibake + accents
                    # corrompus dans les CSV/JSON). On decomprime gzip si besoin.
                    content = r.content
                    if content[:2] == b"\x1f\x8b":
                        try:
                            content = gzip.decompress(content)
                        except Exception:
                            pass
                    body = content.decode("utf-8", errors="replace")
                    res = FetchResult(status=200, text=body, url=str(r.url), elapsed=elapsed)
                    self._cache_put(url, res, ttl)
                    self.db.record_health(self.source_name, True)
                    return res
                if r.status_code in RETRYABLE_STATUS:
                    ra = r.headers.get("Retry-After")
                    delay = float(ra) if (ra or "").isdigit() else self.backoff * (2 ** attempt)
                    last_err = f"HTTP {r.status_code}"
                    self.log.warning("HTTP %s sur %s -> retry %d dans %.1fs",
                                     r.status_code, url, attempt + 1, delay)
                    time.sleep(min(delay, 120))
                    continue
                # 403/404 etc. : echec non reessayable
                self.db.record_health(self.source_name, False, f"HTTP {r.status_code} {url[:120]}")
                return None
            except requests.RequestException as e:
                last_err = repr(e)[:200]
                delay = self.backoff * (2 ** attempt) + random.uniform(0, 1)
                self.log.warning("Erreur reseau sur %s (%s) -> retry %d dans %.1fs",
                                 url, last_err, attempt + 1, delay)
                time.sleep(min(delay, 120))
        self.db.record_health(self.source_name, False, last_err)
        return None
