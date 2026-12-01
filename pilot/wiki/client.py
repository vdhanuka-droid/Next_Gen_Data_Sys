"""Wikimedia action-API client for the prefetch experiment.

Read-only. Follows the etiquette committed in config/wiki/prefetch_rules.json: a descriptive
User-Agent, at most 2 concurrent requests across the whole process, a minimum gap between request
starts, backoff on 429 and 5xx, and an on-disk cache so repeated analysis never re-requests.

The User-Agent contact string comes from WIKI_UA_CONTACT at run time and is never written to the
repository. With no contact set, a generic client string is sent.
"""
from __future__ import annotations

import hashlib
import json
import os
import ssl
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CACHE = PROJECT_ROOT / "external/wiki/cache"
ENDPOINT = "https://en.wikipedia.org/w/api.php"

MAX_CONCURRENT = 2
MIN_GAP_S = 0.10
MAX_RETRIES = 4
TIMEOUT_S = 30
SEARCH_LIMIT = 10
EXTRACT_CHARS = 6000          # committed truncation of a page body handed to the model


def ssl_context() -> ssl.SSLContext:
    """Verified TLS. This Python framework build ships no root store, so certifi's bundle is used
    when present; verification is never disabled."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def user_agent() -> str:
    contact = os.environ.get("WIKI_UA_CONTACT", "").strip()
    base = "wiki-prefetch-research/0.1"
    return f"{base} ({contact})" if contact else \
        f"{base} (local research prototype; read-only; low volume)"


class Client:
    """Shared across the agent and any prefetcher, so the concurrency cap is global."""

    def __init__(self, cache: Optional[Path] = None, read_cache: bool = False,
                 write_cache: bool = True):
        self.sem = threading.Semaphore(MAX_CONCURRENT)
        self.lock = threading.Lock()
        self.last_start = 0.0
        self.cache = cache or CACHE
        # Timed runs must never be served from the cache, or a repeated fetch would be
        # recorded as free. Reads are opt-in; writes make the bodies available for the later
        # byte-identity check at no extra request.
        self.read_cache, self.write_cache = read_cache, write_cache
        self.cache.mkdir(parents=True, exist_ok=True)
        self.ua = user_agent()
        self.ssl = ssl_context()
        self.n_requests = 0
        self.n_cache_hits = 0

    # -------------------------------------------------------------- transport

    def _key(self, params: dict) -> str:
        return hashlib.sha256(
            json.dumps(params, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _get(self, params: dict) -> dict:
        """One API request. Returns {'body','status','bytes','sha256','from_cache','wall_s'}."""
        params = {**params, "format": "json", "formatversion": "2"}
        key = self._key(params)
        cached = self.cache / f"{key}.json"
        if self.read_cache and cached.exists():
            rec = json.loads(cached.read_text())
            rec["from_cache"] = True
            rec["wall_s"] = 0.0
            with self.lock:
                self.n_cache_hits += 1
            return rec

        url = f"{ENDPOINT}?{urllib.parse.urlencode(params)}"
        delay = 1.0
        for attempt in range(MAX_RETRIES):
            with self.sem:
                with self.lock:                      # minimum gap between request STARTS
                    wait = MIN_GAP_S - (time.perf_counter() - self.last_start)
                    if wait > 0:
                        time.sleep(wait)
                    self.last_start = time.perf_counter()
                    self.n_requests += 1
                t0 = time.perf_counter()
                req = urllib.request.Request(url, headers={
                    "User-Agent": self.ua, "Accept": "application/json",
                    "Accept-Encoding": "gzip, deflate"})
                try:
                    with urllib.request.urlopen(req, timeout=TIMEOUT_S, context=self.ssl) as r:
                        raw = r.read()
                        if r.headers.get("Content-Encoding") == "gzip":
                            import gzip
                            raw = gzip.decompress(raw)
                        status = r.status
                    wall = time.perf_counter() - t0
                except urllib.error.HTTPError as e:
                    status, raw, wall = e.code, e.read(), time.perf_counter() - t0
                except Exception as e:               # transport failure: back off and retry
                    if attempt == MAX_RETRIES - 1:
                        raise
                    time.sleep(delay)
                    delay *= 2
                    continue
            if status == 429 or 500 <= status < 600:
                if attempt == MAX_RETRIES - 1:
                    break
                time.sleep(delay)
                delay *= 2
                continue
            break

        rec = {"body": raw.decode("utf-8", "replace"), "status": status, "bytes": len(raw),
               "sha256": hashlib.sha256(raw).hexdigest(), "from_cache": False, "wall_s": wall}
        if self.write_cache and status == 200:
            cached.write_text(json.dumps({k: rec[k] for k in
                                          ("body", "status", "bytes", "sha256")}))
        return rec

    # -------------------------------------------------------------- the two tools

    def search(self, query: str) -> dict:
        r = self._get({"action": "query", "list": "search", "srsearch": query,
                       "srlimit": SEARCH_LIMIT, "srprop": "snippet"})
        try:
            hits = json.loads(r["body"]).get("query", {}).get("search", [])
        except json.JSONDecodeError:
            hits = []
        results = [{"rank": i + 1, "title": h.get("title", ""),
                    "snippet": _strip_tags(h.get("snippet", ""))}
                   for i, h in enumerate(hits)]
        return {**r, "results": results}

    def open(self, title: str) -> dict:
        r = self._get({"action": "query", "prop": "extracts", "explaintext": "1",
                       "redirects": "1", "titles": title})
        text, resolved, missing = "", title, False
        try:
            pages = json.loads(r["body"]).get("query", {}).get("pages", [])
            if pages:
                p = pages[0]
                missing = bool(p.get("missing"))
                resolved = p.get("title", title)
                text = p.get("extract", "") or ""
        except json.JSONDecodeError:
            pass
        return {**r, "title_requested": title, "title_resolved": resolved, "missing": missing,
                "text_full_chars": len(text), "text": text[:EXTRACT_CHARS],
                "truncated": len(text) > EXTRACT_CHARS}


def _strip_tags(s: str) -> str:
    out, depth = [], 0
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out).replace("&quot;", '"').replace("&amp;", "&").strip()
