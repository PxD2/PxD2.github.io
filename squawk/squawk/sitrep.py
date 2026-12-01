# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Sit rep: is everything linked, and what is it doing right now.

Every Squawk process on a computer (the network hub, the USB link) writes what happens to one shared event file
and its link state to one presence file, so one page and one spoken line can show the whole picture:

    GET /sitrep        the page (phone or desktop; refreshes itself)
    GET /api/sitrep    the same as JSON
    "sit rep"          spoken: links, GPUs, what's running, what's waiting
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

def _home() -> Path:
    return Path(os.environ.get("SQUAWK_STATE") or Path.home())


def _events() -> Path:
    return _home() / ".squawk_events.jsonl"


def _presence() -> Path:
    return _home() / ".squawk_presence.json"
ASK = re.compile(r"^\W*(sit ?rep|sitrep|situation report|status report|status|are you (linked|working|online|connected)|"
                 r"what are you (doing|working on))\W*$", re.I)
_lock = threading.Lock()


def event(kind: str, text: str, path: Path | None = None, **kw) -> None:
    """Append one line to the shared feed (and keep the file short)."""
    path = path or _events()
    line = json.dumps({"t": round(time.time(), 1), "kind": kind, "text": str(text)[:300], "pid": os.getpid(), **kw},
                      ensure_ascii=False)
    with _lock:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            if path.stat().st_size > 400_000:            # keep the newest ~1000 lines
                keep = path.read_text(encoding="utf-8", errors="replace").splitlines()[-1000:]
                path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        except OSError:
            pass


def recent(n: int = 30, path: Path | None = None) -> list[dict]:
    path = path or _events()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def presence(key: str, state: dict, path: Path | None = None) -> None:
    """One process says how its link is (e.g. key "usb": {"state": "connected", "port": "COM3"})."""
    path = path or _presence()
    with _lock:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d[key] = {**state, "t": round(time.time(), 1), "pid": os.getpid()}
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(d), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass


def read_presence(path: Path | None = None) -> dict:
    path = path or _presence()
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _ago(t: float | None) -> str:
    if not t:
        return "never"
    s = int(time.time() - t)
    return f"{s}s ago" if s < 90 else (f"{s // 60}m ago" if s < 5400 else f"{s // 3600}h ago")


_bench_cache: dict[str, tuple[float, dict]] = {}


def _bench(b) -> dict:
    """A workshop bench's state, checked at most every 15 s (a machine that is off costs a timeout)."""
    hit = _bench_cache.get(b.name)
    if hit and time.time() - hit[0] < 15:
        return {**hit[1], "state": "busy" if b.busy and hit[1]["state"] != "down" else hit[1]["state"]}
    try:
        ms = b.models()
        up = sorted(b.loaded() & set(ms))
        e = {"name": f"Workshop: {b.name}", "state": "busy" if b.busy else "ok",
             "detail": f"{len(ms)} offline models" + (f", loaded {', '.join(up)}" if up else "")}
    except (OSError, ValueError):
        e = {"name": f"Workshop: {b.name}", "state": "down", "detail": "not answering"}
    _bench_cache[b.name] = (time.time(), e)
    return e


def build(hub) -> dict:
    """Everything the page shows. Each item: name, state (ok | busy | warn | down), detail."""
    links, work = [], []
    from . import __version__
    links.append({"name": "Hub", "state": "ok", "detail": f"Squawk {__version__} answering"})
    pres = read_presence()
    for key, p in sorted(pres.items()):
        if key.startswith("work:"):
            if time.time() - p.get("t", 0) < 3600:
                for j in p.get("running", []):
                    work.append({"name": p.get("label", "Working"), "state": "busy",
                                 "detail": f"{j['task'][:90]} ({j.get('kind', '')}, {int(time.time() - j['t'])}s)"})
            continue
        age = time.time() - p.get("t", 0)
        st = p.get("state", "?")
        state = "down" if age > 90 else ("ok" if st == "connected" else "warn")
        links.append({"name": p.get("label", key), "state": state,
                      "detail": f"{st} {p.get('port', '')} {p.get('device', '')}".strip() + f", seen {_ago(p.get('t'))}"
                                + (f", last talk {_ago(p.get('last_talk'))}" if p.get("last_talk") else "")})
    for n in hub.fleet.nodes:
        g = n.gpu or {}
        gpu = ""
        if g.get("vram_total_mb"):
            gpu = f"GPU {g.get('util', 0)}% busy, {g['vram_free_mb'] / 1024:.1f} of {g['vram_total_mb'] / 1024:.0f} GB free"
        links.append({"name": f"Models: {n.name}", "state": "ok" if n.alive else "down",
                      "detail": (gpu + "; " if gpu else "") + (", ".join(n.chat_models()[:3]) or n.last_error or "no models"),
                      "gpu": g or None})
    ws = getattr(hub, "workshop", None)
    for b in (ws.benches if ws else []):
        links.append(_bench(b))
    for a in getattr(hub.jobs, "agents", []):
        links.append({"name": f"Jobs: {a.name}", "state": "ok" if a.alive else "down",
                      "detail": f"{len(a.jobs)} voice jobs" if a.alive else "agent not answering"})
    relay = getattr(hub, "relay", None)
    if relay:
        fresh = [p for p in relay.outbox.glob("*.json") if time.time() - p.stat().st_mtime < 7200] \
            if relay.outbox.is_dir() else []
        pending = len(fresh)
        replies = len(list(relay.inbox.glob("*.json"))) if relay.inbox.is_dir() else 0
        waiting = len(getattr(hub, "relay_waiting", []))
        links.append({"name": f"Relay: {relay.agent}", "state": "warn" if pending else "ok",
                      "detail": (f"{pending} message(s) not picked up yet" if pending else "nothing waiting to be picked up")
                                + (f"; {replies + waiting} reply(ies) to read out" if replies + waiting else "")})
    if ws and ws.out_dir.is_dir():                     # finished work from any process: the notes themselves
        for p in sorted(ws.out_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:4]:
            head = p.read_text(encoding="utf-8", errors="replace")[:600]
            model = (re.search(r"^model:\s*(.+)$", head, re.M) or [None, "?"])[1]
            secs = (re.search(r"^seconds:\s*(\d+)", head, re.M) or [None, "?"])[1]
            work.append({"name": "Workshop done", "state": "warn" if "NEEDS HELP" in p.read_text(errors="replace") else "ok",
                         "detail": f"{p.stem[16:] or p.stem} - {model}, {secs}s, {_ago(p.stat().st_mtime)}", "file": p.name})
    orders = getattr(hub, "orders", None)
    if orders and orders.dir.is_dir():
        for p in sorted(orders.dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
            head = p.read_text(encoding="utf-8", errors="replace")[:400]
            st = (re.search(r"^status:\s*(\w+)", head, re.M) or [None, "open"])[1]
            if st == "open" and time.time() - p.stat().st_mtime > 86400:
                st = "no reply in a day"
            work.append({"name": "Work order", "state": "busy" if st == "open" else ("warn" if st != "answered" else "ok"),
                         "detail": f"{p.stem[16:] or p.stem}: " + (f"waiting on {relay.agent}" if st == "open" and relay else st)
                                   + f", sent {_ago(p.stat().st_mtime)}"})
    sch = getattr(hub, "schedule", None)
    if sch:
        sch._fresh()
        for it in sorted(sch.items, key=lambda x: x["next"])[:5]:
            work.append({"name": "Scheduled", "state": "ok", "detail": sch.describe(it)})
    return {"time": time.time(), "links": links, "work": work, "events": recent(40)[::-1],
            "summary": spoken_from(links, work)}


def spoken_from(links: list[dict], work: list[dict]) -> str:
    down = [x["name"] for x in links if x["state"] == "down"]
    said = []
    usb = next((x for x in links if x["name"].lower().startswith(("usb", "handheld"))), None)
    if usb:
        said.append("Linked over USB." if usb["state"] == "ok" else f"USB link: {usb['detail']}.")
    gpu = next((x for x in links if x.get("gpu")), None)
    if gpu:
        g = gpu["gpu"]
        said.append(f"GPU {g.get('util', 0)} percent busy, {g['vram_free_mb'] / 1024:.1f} gigabytes free.")
    said.append(f"{len([x for x in links if x['state'] in ('ok', 'busy')])} of {len(links)} links up"
                + (f"; down: {', '.join(down[:3])}." if down else "."))
    busy = [x for x in work if x["state"] == "busy"]
    tasks = [x for x in busy if x["name"] != "Work order"]
    orders = len(busy) - len(tasks)
    if tasks:
        said.append(f"Working on {len(tasks)}: " + "; ".join(re.split(r" \(", x["detail"])[0][:60] for x in tasks[:2]) + ".")
    if orders:
        said.append(f"{orders} work order{'s' if orders > 1 else ''} waiting on Claude.")
    if not busy:
        said.append("Nothing running.")
    nxt = next((x for x in work if x["name"] == "Scheduled"), None)
    if nxt:
        said.append(f"Next scheduled: {nxt['detail']}.")
    return " ".join(said)
