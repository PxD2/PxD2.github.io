# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk Agent: runs named jobs on a machine (a Pi 5, a workstation, a server) when the hub asks.

Security model
- The agent only runs jobs written in ITS OWN local jobs file. The hub sends a job name, never a command.
- Commands run without a shell, with a time limit, and their output is cut to a short tail.
- Every request must carry the agent key (X-Squawk-Key). The agent refuses to start on the network without one.

    python -m squawk.agent --jobs ~/.squawk-jobs.json --bind 0.0.0.0 --port 8651

jobs file:
{
  "key": "change-me",
  "jobs": {
    "uptime":  {"say": "system uptime", "cmd": ["uptime", "-p"]},
    "reboot":  {"say": "reboot this machine", "cmd": ["sudo", "systemctl", "reboot"], "confirm": true},
    "backup":  {"say": "back up the projects folder", "cmd": ["/home/pi/bin/backup.sh"], "timeout": 600}
  }
}
"""
from __future__ import annotations

import argparse
import hmac
import json
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__

MAX_OUT = 2000


def load_jobs(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    jobs = {}
    for name, j in (cfg.get("jobs") or {}).items():
        cmd = j.get("cmd")
        if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd)):
            raise ValueError(f"job {name!r}: cmd must be a non-empty list of strings (no shell strings)")
        jobs[name] = {"say": j.get("say", name), "cmd": cmd, "confirm": bool(j.get("confirm", False)),
                      "timeout": int(j.get("timeout", 60))}
    return {"key": cfg.get("key", ""), "jobs": jobs}


def run_job(job: dict) -> dict:
    t0 = time.time()
    try:
        p = subprocess.run(job["cmd"], capture_output=True, text=True, timeout=job["timeout"], shell=False)
        out = (p.stdout + ("\n" + p.stderr if p.stderr else "")).strip()
        return {"ok": p.returncode == 0, "code": p.returncode, "output": out[-MAX_OUT:], "seconds": round(time.time() - t0, 2)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": None, "output": f"timed out after {job['timeout']} s", "seconds": job["timeout"]}
    except FileNotFoundError as e:
        return {"ok": False, "code": None, "output": f"not found: {e.filename}", "seconds": 0}


def make_handler(state: dict):
    class H(BaseHTTPRequestHandler):
        server_version = f"SquawkAgent/{__version__}"

        def log_message(self, *a):
            pass

        def _j(self, obj, code=200):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _ok(self) -> bool:
            key = state["key"]
            return not key or hmac.compare_digest(self.headers.get("X-Squawk-Key", ""), key)

        def do_GET(self):
            if not self._ok():
                return self._j({"error": "key required"}, 401)
            if self.path == "/jobs":
                return self._j({"jobs": {n: {"say": j["say"], "confirm": j["confirm"]} for n, j in state["jobs"].items()}})
            if self.path == "/health":
                return self._j({"ok": True, "version": __version__, "jobs": len(state["jobs"])})
            self._j({"error": "not found"}, 404)

        def do_POST(self):
            if not self._ok():
                return self._j({"error": "key required"}, 401)
            if self.path != "/run":
                return self._j({"error": "not found"}, 404)
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except json.JSONDecodeError:
                return self._j({"error": "bad json"}, 400)
            job = state["jobs"].get(req.get("job", ""))
            if not job:
                return self._j({"error": "unknown job"}, 404)
            if job["confirm"] and not req.get("confirmed"):
                return self._j({"error": "confirmation required", "confirm": True}, 409)
            self._j(run_job(job))

    return H


def main(argv=None):
    ap = argparse.ArgumentParser(prog="squawk.agent", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", default=str(Path.home() / ".squawk-jobs.json"))
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8651)
    a = ap.parse_args(argv)
    state = load_jobs(Path(a.jobs))
    if a.bind not in ("127.0.0.1", "localhost") and not state["key"]:
        sys.exit("Refusing to serve jobs to the network without a key. Add \"key\" to the jobs file.")
    srv = ThreadingHTTPServer((a.bind, a.port), make_handler(state))
    print(f"Squawk Agent {__version__}: {len(state['jobs'])} jobs on {a.bind}:{a.port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
