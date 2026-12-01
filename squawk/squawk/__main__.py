# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Run the Squawk hub:  python -m squawk  [--config squawk.json] [--scan 192.168.1] [--bind 0.0.0.0]"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .hub import serve

DEFAULT = {
    "bind": "127.0.0.1",
    "port": 8650,
    "refresh_seconds": 30,
    "remember_facts": True,     # keep answers a source confirmed (~/.squawk_facts.json) and reuse them
    "nodes": [{"name": "this computer", "url": "http://127.0.0.1:13305/api/v1"}],
}


def load(path: Path) -> dict:
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
    else:
        saved = dict(DEFAULT)
        print(f"Wrote a starter config to {path}")
    if not saved.get("stand_code"):           # The Lemonade Stand: one code per hub, made once and kept
        from .stand import new_code
        saved["stand_code"] = new_code()
        path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    elif not path.exists():
        path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    return {**DEFAULT, **saved}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="squawk", description=__doc__)
    ap.add_argument("--config", default=str(Path.home() / ".squawk.json"))
    ap.add_argument("--bind", help="127.0.0.1 (this computer only) or 0.0.0.0 (let other devices on the network in)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--scan", nargs="*", help="hosts or /24 prefixes to probe for Lemonade at start, e.g. 192.168.1")
    ap.add_argument("--open", action="store_true", help="open the Squawk page in the browser once it is running")
    a = ap.parse_args(argv)
    cfg = load(Path(a.config))
    local = Path(__file__).resolve().parent.parent / "local.json"   # this install's own extras (agents, ...); never shipped
    if local.exists():
        try:
            cfg.update(json.loads(local.read_text(encoding="utf-8")))
        except ValueError:
            print(f"Ignoring {local}: not valid JSON")
    if a.bind:
        cfg["bind"] = a.bind
    if a.port:
        cfg["port"] = a.port
    if a.scan:
        from .nodes import Fleet
        f = Fleet()
        for n in f.scan(a.scan):
            if not any(x.get("url") == n.url for x in cfg["nodes"]):
                cfg["nodes"].append({"name": n.name, "url": n.url})
        print(f"Scan found {len(f.nodes)} Lemonade server(s).")
    if a.open:
        import threading
        import webbrowser
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{cfg.get('port', 8650)}/")).start()
    serve(cfg)


if __name__ == "__main__":
    sys.exit(main())
