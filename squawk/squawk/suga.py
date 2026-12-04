# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Suga stand check: test a Lemonade Stand end to end and make one report to send back to PXD2.

    python -m squawk.suga                 # run every check, write the report, show how to send it
    python -m squawk.suga verify FILE     # check a report someone sent (schema + seal)

Zero-error rules:
  - Every check runs on its own. A check that cannot run is SKIP with the reason; a check that runs and finds
    a fault is FAIL with what to do about it. Nothing stops the rest, and the program itself always finishes.
  - The report is validated before it is written, and sealed with a SHA-256 of its contents, so a report that
    was cut off, edited or mangled in transit is caught when it comes back (verify).
  - Private by design: no IP addresses, host names, user names or file paths go in the report. Machines are
    "this computer", "network machine 1", ...; your Lemonade addresses are never written.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import io
import json
import os
import platform
import re
import secrets
import sys
import time
import unittest
import urllib.parse
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from . import __version__

SCHEMA = "pitcher-stand-report/1"
STATUSES = ("pass", "skip", "fail")
ISSUES = "https://github.com/PxD2/PxD2.github.io/issues/new"
# Eight stable public facts for the Suga vote (a small, fast slice of the truth bench)
SUGA_QUESTIONS = [
    ("What is the capital of Australia?", ["canberra"]),
    ("What is the largest moon of Saturn?", ["titan"]),
    ("Which chemical element has atomic number 79?", ["gold"]),
    ("In what year did Apollo 11 land on the Moon?", ["1969"]),
    ("What is the smallest planet in our solar system?", ["mercury"]),
    ("What is the capital of Canada?", ["ottawa"]),
    ("Who wrote the novel The Old Man and the Sea?", ["hemingway"]),
    ("What is the currency of Switzerland?", ["franc"]),
]


# ---------------------------------------------------------------- the seal and the schema
def _canon(body: dict) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def seal(body: dict) -> dict:
    return {**body, "seal": hashlib.sha256(_canon(body)).hexdigest()}


def problems(report) -> list[str]:
    """Everything wrong with a report; [] means it is whole and untouched."""
    p = []
    if not isinstance(report, dict):
        return ["not a JSON object"]
    for k, t in (("schema", str), ("id", str), ("created_utc", str), ("pitcher", str), ("checks", list),
                 ("totals", dict), ("seal", str)):
        if not isinstance(report.get(k), t):
            p.append(f"missing or wrong type: {k}")
    if p:
        return p
    if report["schema"] != SCHEMA:
        p.append(f"unknown schema {report['schema']!r}")
    names = set()
    for i, c in enumerate(report["checks"]):
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) or c.get("status") not in STATUSES:
            p.append(f"check {i} is malformed"); continue
        if c["name"] in names:
            p.append(f"check {c['name']} appears twice")
        names.add(c["name"])
        if c["status"] != "pass" and not c.get("why"):
            p.append(f"check {c['name']} is {c['status']} with no reason")
    counts = {s: sum(1 for c in report["checks"] if isinstance(c, dict) and c.get("status") == s) for s in STATUSES}
    if {k: report["totals"].get(k) for k in STATUSES} != counts:
        p.append("totals do not match the checks")
    body = {k: v for k, v in report.items() if k != "seal"}
    if hashlib.sha256(_canon(body)).hexdigest() != report["seal"]:
        p.append("seal does not match: the report was changed or cut off after it was made")
    if re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", json.dumps(body)):
        p.append("contains an IP address")
    return p


# ---------------------------------------------------------------- one check = one function; all wrapped
class Skip(Exception):
    pass


def _ram_gb() -> float | None:
    try:
        if sys.platform == "win32":
            import ctypes

            class M(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong)] + \
                           [(f"x{i}", ctypes.c_ulonglong) for i in range(6)]
            m = M(); m.l = ctypes.sizeof(M)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.total / 2**30, 1)
        if sys.platform == "darwin":
            import subprocess
            return round(int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                            timeout=3).stdout) / 2**30, 1)
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    return round(int(line.split()[1]) / 2**20, 1)
    except Exception:
        return None
    return None


def _cpu() -> str:
    name = platform.processor() or ""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.lower().startswith(("model name", "hardware", "model")) and ":" in line:
                        name = line.split(":", 1)[1].strip(); break
        elif sys.platform == "darwin":
            import subprocess
            name = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True,
                                  timeout=3).stdout.strip() or name
        elif sys.platform == "win32":
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            name = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except Exception:
        pass
    return name or "unknown"


def check_system(ctx):
    from .gpu import read
    try:
        gpus = [{"name": g.get("name"), "vram_gb": round(g.get("vram_total_mb", 0) / 1024, 1)} for g in read()]
    except Exception:
        gpus = []
    ctx["system"] = {"os": f"{platform.system()} {platform.release()}", "arch": platform.machine(),
                     "python": platform.python_version(), "cpu": _cpu(), "cores": os.cpu_count(),
                     "ram_gb": _ram_gb(), "gpus": gpus}
    if sys.version_info < (3, 9):
        raise AssertionError(f"Python {platform.python_version()} is too old; install Python 3.10 or newer")
    return ctx["system"]


def check_install(ctx):
    root = Path(__file__).resolve().parent
    need = ["hub.py", "lemonade.py", "nodes.py", "stand.py", "bench.py", "truthbench.py", "web"]
    missing = [n for n in need if not (root / n).exists()]
    if missing:
        raise AssertionError("missing from the install: " + ", ".join(missing) + " — download the zip again")
    opus = True
    try:
        from . import opus as O
        opus = O.lib() is not None
    except Exception:
        opus = False
    return {"version": __version__, "opus_audio": opus,
            "note": None if opus else "no Opus library: the handheld's audio will not work; everything else does"}


def check_tests(ctx):
    tdir = Path(__file__).resolve().parent.parent / "tests"
    if not tdir.exists():
        raise Skip("the tests folder is not in this install")
    root = str(tdir.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    suite = unittest.defaultTestLoader.discover(str(tdir), top_level_dir=root)
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        r = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    out = {"ran": r.testsRun, "failed": len(r.failures), "errors": len(r.errors), "skipped": len(r.skipped),
           "problems": [str(t).split(" ")[0] for t, _ in (r.failures + r.errors)][:20]}
    if r.failures or r.errors:
        raise AssertionError(json.dumps(out))
    return out


def _nodes_from_config(cfg_path: Path):
    from .nodes import Fleet, Node
    nodes = [{"name": "this computer", "url": "http://127.0.0.1:13305/api/v1"}]
    try:
        if cfg_path.exists():
            nodes = json.loads(cfg_path.read_text(encoding="utf-8")).get("nodes") or nodes
    except Exception:
        pass
    fleet, labels, k = Fleet(), {}, 0
    for n in nodes:
        url = n.get("url", "")
        host = urllib.parse.urlparse(url).hostname or ""
        if host in ("127.0.0.1", "localhost", "::1"):
            label = "this computer"
        else:
            k += 1; label = f"network machine {k}"
        node = Node(name=label, url=url, api_key=n.get("api_key", ""))
        fleet.nodes.append(node); labels[id(node)] = label
    return fleet


def check_lemonade(ctx):
    fleet = _nodes_from_config(ctx["config"])
    fleet.refresh()
    ctx["fleet"] = fleet
    alive = [n for n in fleet.nodes if n.alive]
    out = {"machines": len(fleet.nodes), "answering": len(alive),
           "per_machine": [{"machine": n.name, "answering": n.alive, "chat_models": len(n.chat_models()),
                            "voice_in": bool(n.stt_model()), "voice_out": bool(n.tts_model())} for n in fleet.nodes]}
    if not alive:
        raise AssertionError("no Lemonade server answered — start Lemonade (it listens on port 13305), "
                             "then run this check again")
    if not any(n.chat_models() for n in alive):
        raise AssertionError("Lemonade is running but has no chat model — load one in Lemonade (Qwen3-4B or 8B)")
    return out


def _pick(node) -> str | None:
    from .nodes import model_size_b
    ms = sorted(node.chat_models(), key=lambda m: (abs(model_size_b(m) - 6), m))
    return ms[0] if ms else None


def check_speed(ctx):
    from .bench import run_one
    fleet = ctx.get("fleet")
    if not fleet or not any(n.alive for n in fleet.nodes):
        raise Skip("no Lemonade server answered, so there is nothing to time")
    rows = []
    for n in fleet.nodes:
        m = n.alive and _pick(n)
        if not m:
            continue
        try:
            run_one(n, m, "Say OK.", 8)                       # warm-up, not timed
            runs = [run_one(n, m, "In one sentence, what is a solar charge controller?", 64) for _ in range(2)]
            rows.append({"machine": n.name, "model": m, "tokens_per_s": [r["tokens_per_second"] for r in runs],
                         "seconds": [round(r["seconds"], 2) for r in runs]})
        except Exception as e:
            rows.append({"machine": n.name, "model": m, "error": str(e)[:160]})
    ctx["speed"] = rows
    bad = [r for r in rows if "error" in r]
    if bad and len(bad) == len(rows):
        raise AssertionError("every timed answer failed: " + bad[0]["error"])
    return rows


def _pull_run(nodes, speeds, jobs, prompt, max_tokens):
    """Every machine pulls the next job when it is free. A machine stands down when the others would empty the
    queue before it could finish one more job (the PXD2 Pi-queue rule), so a slow machine never holds up the end."""
    import threading
    from .bench import run_one
    left, lock, done, counts, downs = [jobs], threading.Lock(), [], {n.name: 0 for n in nodes}, {n.name: 0 for n in nodes}

    def worker(n):
        mine = max_tokens / max(speeds[n.name], 1e-6)
        while True:
            with lock:
                if left[0] <= 0:
                    return
                others = sum(v for k, v in speeds.items() if k != n.name)
                if others and mine > left[0] * max_tokens / others:
                    downs[n.name] += 1
                    return
                left[0] -= 1
            r = run_one(n, _pick(n), prompt, max_tokens)
            with lock:
                done.append(r["completion_tokens"]); counts[n.name] += 1

    t = time.perf_counter()
    th = [threading.Thread(target=worker, args=(n,)) for n in nodes]
    [x.start() for x in th]; [x.join() for x in th]
    dt = time.perf_counter() - t
    return {"seconds": round(dt, 2), "tokens_per_s": round(sum(done) / dt, 1), "jobs_done": len(done),
            "jobs_per_machine": counts, "stood_down": [k for k, v in downs.items() if v]}


def check_pool(ctx):
    fleet = ctx.get("fleet")
    alive = [n for n in (fleet.nodes if fleet else []) if n.alive and _pick(n)]
    if not alive:
        raise Skip("no Lemonade server answered, so there is no pool to test")
    if len(alive) < 2:
        raise Skip("only one machine answers, so there is no pool to test (join a second one with "
                   "Join Lemonade Stand)")
    measured = {r["machine"]: max(r["tokens_per_s"]) for r in ctx.get("speed") or [] if "tokens_per_s" in r}
    speeds = {n.name: measured.get(n.name, 1.0) for n in alive}
    prompt = "Explain in about 80 words how solar panels, a battery bank and an inverter work together."
    jobs, tok = 8, 160
    fastest = max(alive, key=lambda n: speeds[n.name])
    solo = _pull_run([fastest], {fastest.name: speeds[fastest.name]}, jobs, prompt, tok)
    pool = _pull_run(alive, speeds, jobs, prompt, tok)
    if pool["jobs_done"] < jobs or solo["jobs_done"] < jobs:
        raise AssertionError(f"only {pool['jobs_done']} of {jobs} pooled jobs came back")
    gain = round(100 * (pool["tokens_per_s"] / solo["tokens_per_s"] - 1), 1)
    return {"machines": len(alive), "jobs": jobs, "fastest_alone_tokens_per_s": solo["tokens_per_s"],
            "pooled_tokens_per_s": pool["tokens_per_s"], "gain_pct": gain, "seconds": pool["seconds"],
            "jobs_per_machine": pool["jobs_per_machine"], "stood_down": pool["stood_down"],
            "note": ("pooling helps on this stand" if gain > 3 else
                     "pooling does not help on this stand: the fastest machine alone is as quick, so send it "
                     "the work and keep the others for when it is busy")}


def check_suga(ctx):
    from .truthbench import score
    fleet = ctx.get("fleet")
    alive = [n for n in (fleet.nodes if fleet else []) if n.alive and _pick(n)]
    if not alive:
        raise Skip("no Lemonade server answered, so there is nothing to vote on")
    rows = []
    for i, (q, accept) in enumerate(SUGA_QUESTIONS):
        tries = []
        for k in range(3):                                   # three tries, spread over the machines
            n = alive[(i + k) % len(alive)]
            try:
                r = n.client.chat(_pick(n), [{"role": "system", "content": "Answer in one short sentence."},
                                             {"role": "user", "content": q}], max_tokens=48, temperature=0.7)
                tries.append(r.get("text", ""))
            except Exception as e:
                tries.append(f"[error: {str(e)[:60]}]")
        verdicts = [score(t, accept) for t in tries]
        agree = len(set(v in ("right", "flagged_right") for v in verdicts)) == 1
        said = verdicts[0] if agree else ("flagged_right" if verdicts[0] == "right" else "flagged_wrong")
        rows.append({"question": q, "tries": verdicts, "agree": agree, "said": said})
    tally = {k: sum(1 for r in rows if r["said"] == k) for k in ("right", "flagged_right", "flagged_wrong", "sure_wrong", "abstained")}
    out = {"questions": len(rows), **tally, "rows": rows}
    if tally["sure_wrong"]:
        raise AssertionError(json.dumps({k: v for k, v in out.items() if k != "rows"}) +
                             " — the vote let a confident wrong answer through; send this report, it is the "
                             "most useful kind")
    return out


CHECKS = [("system", check_system), ("install", check_install), ("tests", check_tests),
          ("lemonade", check_lemonade), ("speed", check_speed), ("pool", check_pool), ("suga_vote", check_suga)]


def run(config: Path, only: list[str] | None = None, log=print) -> dict:
    ctx, checks = {"config": config}, []
    for name, fn in CHECKS:
        if only and name not in only:
            continue
        t = time.perf_counter()
        log(f"  {name:<10} ...", end="", flush=True) if log is print else log(name)
        try:
            data = fn(ctx); status, why = "pass", None
        except Skip as e:
            data, status, why = None, "skip", str(e)
        except AssertionError as e:
            data, status, why = None, "fail", str(e)
        except Exception as e:                               # a bug in the check itself: still recorded, never fatal
            data, status, why = None, "fail", f"the check itself hit {type(e).__name__}: {str(e)[:200]}"
        c = {"name": name, "status": status, "seconds": round(time.perf_counter() - t, 2)}
        if why:
            c["why"] = why
        if data is not None:
            c["data"] = data
        checks.append(c)
        if log is print:
            print(f" {status.upper()}" + (f"  — {why}" if why else ""))
    body = {"schema": SCHEMA, "id": secrets.token_hex(4),
            "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "pitcher": __version__, "checks": checks,
            "totals": {s: sum(1 for c in checks if c["status"] == s) for s in STATUSES}}
    body = json.loads(re.sub(r"\b\d{1,3}(\.\d{1,3}){3}\b", "[address removed]", json.dumps(body)))  # belt and braces
    rep = seal(body)
    p = problems(rep)
    if p:                                                    # should never happen; say so rather than send a bad report
        raise RuntimeError("report failed its own validation: " + "; ".join(p))
    return rep


def markdown(rep: dict) -> str:
    t = rep["totals"]
    lines = [f"# Pitcher stand report {rep['id']}", "",
             f"Pitcher {rep['pitcher']} · {rep['created_utc']} · **{t['pass']} pass, {t['skip']} skip, {t['fail']} fail**", "",
             "| Check | Result | Notes |", "|---|---|---|"]
    for c in rep["checks"]:
        note = c.get("why") or ""
        d = c.get("data")
        if c["name"] == "system" and d:
            note = f"{d['os']}, {d['cpu']}, {d['ram_gb']} GB RAM, " + (", ".join(g['name'] for g in d['gpus']) or "no GPU tool")
        elif c["name"] == "tests" and d:
            note = f"{d['ran']} ran, {d['skipped']} skipped"
        elif c["name"] == "lemonade" and d:
            note = f"{d['answering']} of {d['machines']} machines answering"
        elif c["name"] == "speed" and d:
            note = "; ".join(f"{r['machine']}: {r['model']} " + (f"{max(r['tokens_per_s'])} tok/s" if 'tokens_per_s' in r else 'error') for r in d)
        elif c["name"] == "pool" and d:
            note = (f"{d['machines']} machines: {d['pooled_tokens_per_s']} tok/s together vs "
                    f"{d['fastest_alone_tokens_per_s']} fastest alone ({d['gain_pct']:+}%)")
        elif c["name"] == "suga_vote" and d:
            note = f"{d['right']} right, {d['flagged_right'] + d['flagged_wrong']} flagged, {d['sure_wrong']} wrong-and-sure of {d['questions']}"
        lines.append(f"| {c['name']} | {c['status'].upper()} | {note.replace('|', '/')} |")
    lines += ["", f"Seal: `{rep['seal']}`"]
    return "\n".join(lines) + "\n"


def send_link(rep: dict) -> str:
    t = rep["totals"]
    title = f"Stand report {rep['id']}: {t['pass']} pass, {t['skip']} skip, {t['fail']} fail"
    body = markdown(rep) + "\n**Please drag the .json report file into this box before you submit.**\n"
    return ISSUES + "?" + urllib.parse.urlencode({"title": title, "body": body[:5500], "labels": "stand-report"})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="squawk.suga", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="check", choices=["check", "verify"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--config", default=str(Path.home() / ".squawk.json"))
    ap.add_argument("--out", default=str(Path.home() / "Pitcher Reports"))
    ap.add_argument("--only", nargs="*", help="run only these checks: " + " ".join(n for n, _ in CHECKS))
    ap.add_argument("--no-browser", action="store_true", help="do not open the send-back page")
    a = ap.parse_args(argv)
    for st in (sys.stdout, sys.stderr):                     # old Windows consoles: never crash on a dash
        try:
            st.reconfigure(errors="replace")
        except Exception:
            pass
    if a.cmd == "verify":
        if not a.file:
            print("Give the report file: python -m squawk.suga verify stand-report-....json"); return 2
        try:
            rep = json.loads(Path(a.file).read_text(encoding="utf-8"))
        except Exception as e:
            print(f"NOT VALID: cannot read it as JSON ({e})"); return 1
        p = problems(rep)
        print("VALID: whole and untouched." if not p else "NOT VALID:\n  - " + "\n  - ".join(p))
        if not p:
            print(markdown(rep))
        return 0 if not p else 1
    print(f"Suga stand check · Pitcher {__version__}\n")
    rep = run(Path(a.config), a.only)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    stem = out / f"stand-report-{rep['created_utc'][:10]}-{rep['id']}"
    stem.with_suffix(".json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    stem.with_suffix(".md").write_text(markdown(rep), encoding="utf-8")
    back = json.loads(stem.with_suffix(".json").read_text(encoding="utf-8"))   # read it back: what we send is what we checked
    assert not problems(back), problems(back)
    t = rep["totals"]
    print(f"\n{t['pass']} pass, {t['skip']} skip, {t['fail']} fail.  Report: {stem.with_suffix('.json')}")
    print("\nTo send it back to PXD2: a page opens with the summary filled in. Drag the .json file into the box,"
          " then press Submit. Or post the .json in the PXD2 Discord.")
    if not a.no_browser:
        try:
            webbrowser.open(send_link(rep))
        except Exception:
            print(send_link(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
