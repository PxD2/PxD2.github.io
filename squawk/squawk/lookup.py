# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Look it up: a locked-down reader that checks a source before Squawk answers.

When the vote's samples disagree, or someone says "look it up" / asks for results, Squawk reads a
trusted page and answers from it, naming the source. The reader is a sandbox, not a full browser:

  * https only, and only hosts on an allowlist (default: en.wikipedia.org), redirects included
  * no cookies, no scripts, no logins, no forms: it only reads text
  * every host must resolve to a public address (no reaching into your own network)
  * 1 MB and 8 seconds per page at most
"""
from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import urllib.parse
import urllib.request

UA = "Squawk/0.2 (The Lemonade Stand; +https://pxd2.github.io/lemonade/)"
DEFAULT_ALLOW = ("en.wikipedia.org",)
MAX_BYTES = 1_000_000
TIMEOUT = 8


class LookupError_(Exception):
    pass


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for *_, addr in infos:
        ip = ipaddress.ip_address(addr[0])
        if not ip.is_global:
            return False
    return bool(infos)


class _Guard(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow):
        self.allow = allow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl, self.allow)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_url(url: str, allow=DEFAULT_ALLOW) -> str:
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or host not in allow or u.username or u.password or (u.port not in (None, 443)):
        raise LookupError_(f"not allowed: {url[:80]}")
    return host


def fetch(url: str, allow=DEFAULT_ALLOW, opener=None) -> bytes:
    host = check_url(url, allow)
    if opener is None:
        if not _public_host(host):
            raise LookupError_(f"{host} doesn't resolve to a public address")
        opener = urllib.request.build_opener(_Guard(allow))      # a fresh opener: no cookie jar at all
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/plain"})
    with opener.open(req, timeout=TIMEOUT) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise LookupError_("page too large")
    return data


def text_of(markup: str) -> str:
    """Readable text from HTML (scripts and styles dropped). Used for allowlisted non-API pages."""
    markup = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", markup)
    markup = re.sub(r"(?s)<[^>]+>", " ", markup)
    return re.sub(r"\s+", " ", html.unescape(markup)).strip()


_QWORDS = set("a an the is are was were of in on at to and or for with by from as it its this that be been what which who "
              "whom whose when where why how do does did can could would should please tell me look up search check".split())


def keywords(question: str) -> str:
    """'What is the tallest mountain in Arizona?' -> 'tallest mountain Arizona'"""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'.-]*", question)
    return " ".join(w for w in words if w.lower() not in _QWORDS) or question


_NAME = re.compile(r"\b([A-Z][a-z0-9'.-]+(?:\s+(?:of|de|del|la|the|[A-Z][a-z0-9'.-]+))+)")


def candidates(answers: list[str], question: str = "", k: int = 3) -> list[str]:
    """Names the tries put forward ('Mount Humphreys', 'Mount Graham'): searching them lets the source decide."""
    asked = set(w.lower() for w in re.findall(r"[A-Za-z]+", question))
    out: list[str] = []
    for a in answers:
        for m in _NAME.findall(a):
            words = [w for w in m.split() if w.lower() not in ("the", "i'm", "i")]
            name = " ".join(words)
            if len(words) >= 2 and not all(w.lower() in asked for w in words) and name not in out:
                out.append(name)
                break                      # the first new name in each answer is the one it is proposing
    return out[:k]


_SUPER = {"tallest": "highest", "biggest": "largest", "longest": "longest", "highest": "tallest"}


def superlative_variant(q: str) -> str:
    """'tallest mountain Arizona' -> 'highest point Arizona' style variant; encyclopedias word these differently."""
    words = q.split()
    for i, w in enumerate(words):
        if w.lower() in ("tallest", "highest") and i + 1 < len(words) and words[i + 1].lower() in ("mountain", "peak", "point"):
            return " ".join(words[:i] + ["highest", "point"] + words[i + 2:])
        if w.lower() in _SUPER and _SUPER[w.lower()] != w.lower():
            return " ".join(words[:i] + [_SUPER[w.lower()]] + words[i + 1:])
    return ""


def wikipedia(queries, n: int = 3, allow=DEFAULT_ALLOW, opener=None) -> list[dict]:
    """Search Wikipedia with one or more queries and return up to n distinct sources: {title, url, text}."""
    if isinstance(queries, str):
        queries = [queries]
    api = "https://en.wikipedia.org/w/api.php?"
    titles: list[str] = []
    for q in queries:
        q = re.sub(r"(?i)^(please\s+)?(look\s+(it|that)?\s*up|search( for)?|check)\s*:?\s*", "", q or "").strip()
        if not q:
            continue
        found = json.loads(fetch(api + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": q, "srlimit": 2, "format": "json"}), allow, opener))
        for h in found.get("query", {}).get("search", []):
            if h["title"] not in titles:
                titles.append(h["title"])
    out = []
    for t in titles[:n]:
        page = json.loads(fetch(api + urllib.parse.urlencode(
            {"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1, "titles": t, "format": "json"}),
            allow, opener))
        for p in page.get("query", {}).get("pages", {}).values():
            txt = (p.get("extract") or "").strip()
            if txt:
                out.append({"title": p.get("title", t), "text": txt[:1500],
                            "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(p.get("title", t).replace(" ", "_"))})
    return out


ASK_FOR_LOOKUP = re.compile(r"(?i)^\s*(please\s+)?(look\s+(it|that)\s+up|check\s+(it|that)|show\s+(me\s+)?(the\s+)?results"
                            r"|search\s+(it|that))\s*[.!?]*\s*$")
LOOKUP_PREFIX = re.compile(r"(?i)^\s*(please\s+)?(look\s+up|search\s+for|search)\s+(?P<q>.+)$")


ABSTAIN = re.compile(r"(?i)couldn.?t confirm|didn.?t find a source|couldn.?t reach a source|couldn.?t read them")


class FactMemory:
    """Answers a source confirmed, kept in one JSON file on this machine: {question key: {answer, sources, when}}.

    Only confirmed look-ups go in (never a model's own guess), and every entry keeps the sources it came from.
    Delete the file to forget everything; `max_items` keeps it small."""

    def __init__(self, path: str, max_items: int = 5000):
        import threading
        from pathlib import Path
        self.path, self.max_items, self._lock = Path(path), max_items, threading.Lock()
        try:
            self.items = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = {}

    @staticmethod
    def key(question: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9 ]+", " ", question.lower()).split())

    def get(self, question: str):
        e = self.items.get(self.key(question))
        return {"answer": e["answer"], "sources": e.get("sources", [])} if e else None

    def put(self, question: str, answer: str, sources: list) -> None:
        import time
        k = self.key(question)
        if not k or not sources:
            return
        with self._lock:
            self.items[k] = {"q": question, "answer": answer, "sources": sources, "when": int(time.time())}
            if len(self.items) > self.max_items:
                for old in sorted(self.items, key=lambda x: self.items[x]["when"])[: len(self.items) - self.max_items]:
                    del self.items[old]
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.items, indent=1), encoding="utf-8")
                tmp.replace(self.path)
            except OSError:
                pass
