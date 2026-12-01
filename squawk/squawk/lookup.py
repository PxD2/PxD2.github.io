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


def wikipedia(question: str, n: int = 2, allow=DEFAULT_ALLOW, opener=None) -> list[dict]:
    """Search Wikipedia and return up to n sources: {title, url, text} (plain text, first ~5000 chars)."""
    q = re.sub(r"(?i)^(please\s+)?(look\s+(it|that)?\s*up|search( for)?|check)\s*:?\s*", "", question).strip() or question
    api = "https://en.wikipedia.org/w/api.php?"
    found = json.loads(fetch(api + urllib.parse.urlencode(
        {"action": "query", "list": "search", "srsearch": q, "srlimit": n, "format": "json"}), allow, opener))
    titles = [h["title"] for h in found.get("query", {}).get("search", [])][:n]
    out = []
    for t in titles:
        page = json.loads(fetch(api + urllib.parse.urlencode(
            {"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1, "titles": t, "format": "json"}),
            allow, opener))
        for p in page.get("query", {}).get("pages", {}).values():
            txt = (p.get("extract") or "").strip()
            if txt:
                out.append({"title": p.get("title", t), "text": txt[:5000],
                            "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(p.get("title", t).replace(" ", "_"))})
    return out


ASK_FOR_LOOKUP = re.compile(r"(?i)^\s*(please\s+)?(look\s+(it|that)\s+up|check\s+(it|that)|show\s+(me\s+)?(the\s+)?results"
                            r"|search\s+(it|that))\s*[.!?]*\s*$")
LOOKUP_PREFIX = re.compile(r"(?i)^\s*(please\s+)?(look\s+up|search\s+for|search)\s+(?P<q>.+)$")
