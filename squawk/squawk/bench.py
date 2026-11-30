# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk bench: the same prompts on every live Lemonade node and model, reported as speed and energy.

    python -m squawk.bench --config ~/.squawk.json --watts base=310 pi5=11 --out bench

Writes bench.md (a table ready to publish) and bench.json (every run). Watts are what your meter reads for
each node while it works; leave them out to get speed only. When the server reports its own statistics
(Lemonade's /api/v1/stats), those numbers are used for time to first token and generation speed.
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
from pathlib import Path

from .lemonade import Lemonade, LemonadeError, _req
from .nodes import Fleet, Node, model_size_b

PROMPTS = [
    ("short", "In one sentence, what is a solar charge controller?", 64),
    ("medium", "Explain, in about 120 words, how a battery bank, an inverter and solar panels work together off grid.", 220),
    ("code", "Write a Python function that returns the n-th Fibonacci number iteratively, with a docstring.", 220),
]


def server_stats(client: Lemonade) -> dict:
    try:
        body, _ = _req(client.base + "/stats", headers=client.headers, timeout=3)
        return json.loads(body)
    except (LemonadeError, json.JSONDecodeError):
        return {}


def run_one(node: Node, model: str, prompt: str, max_tokens: int) -> dict:
    c = node.client
    r = c.chat(model, [{"role": "user", "content": prompt}], max_tokens=max_tokens, temperature=0)
    st = server_stats(c)
    tps = st.get("tokens_per_second") or r["tokens_per_second"]
    return {"seconds": r["seconds"], "completion_tokens": r["completion_tokens"],
            "tokens_per_second": round(float(tps), 2),
            "time_to_first_token": st.get("time_to_first_token"),
            "server_stats": bool(st)}


def bench(fleet: Fleet, watts: dict[str, float], repeats: int = 2, models: list[str] | None = None) -> list[dict]:
    rows = []
    for node in fleet.nodes:
        if not node.alive:
            continue
        for model in node.chat_models():
            if models and model not in models:
                continue
            runs, errors = [], 0
            try:
                run_one(node, model, PROMPTS[0][1], 8)          # warm-up: load the model, not timed
            except LemonadeError:
                errors += 1
            for _ in range(repeats):
                for name, prompt, mt in PROMPTS:
                    try:
                        runs.append({"prompt": name, **run_one(node, model, prompt, mt)})
                    except LemonadeError:
                        errors += 1
            if not runs:
                rows.append({"node": node.name, "model": model, "error": "no successful runs"})
                continue
            tps = statistics.median(r["tokens_per_second"] for r in runs)
            ttft = [r["time_to_first_token"] for r in runs if r["time_to_first_token"] is not None]
            w = watts.get(node.name)
            rows.append({
                "node": node.name, "model": model, "size_b": model_size_b(model), "runs": len(runs), "errors": errors,
                "tokens_per_second": round(tps, 2),
                "time_to_first_token": round(statistics.median(ttft), 3) if ttft else None,
                "watts": w, "tokens_per_wh": round(tps * 3600 / w, 1) if w else None,
                "detail": runs,
            })
    return rows


def markdown(rows: list[dict], meta: dict) -> str:
    out = ["# Squawk bench", "",
           f"Run {meta['when']} · {meta['repeats']}× each of {len(PROMPTS)} prompts after a warm-up · median values", ""]
    out += ["| Node | Model | Size (B) | Tokens/s | First token (s) | Watts | Tokens/Wh |",
            "|---|---|---:|---:|---:|---:|---:|"]
    for r in rows:
        if "error" in r:
            out.append(f"| {r['node']} | {r['model']} | | failed | | | |")
            continue
        f = lambda v: "–" if v in (None, 0) else v  # noqa: E731
        out.append(f"| {r['node']} | {r['model']} | {f(r['size_b'])} | {r['tokens_per_second']} | "
                   f"{f(r['time_to_first_token'])} | {f(r['watts'])} | {f(r['tokens_per_wh'])} |")
    out += ["", "Prompts:", *[f"- **{n}** ({mt} tokens max): {p}" for n, p, mt in PROMPTS], "",
            "Method: each model gets one untimed warm-up, then every prompt runs the set number of times at "
            "temperature 0. Tokens per second comes from the server's own statistics when it reports them, "
            "otherwise from completion tokens over wall-clock time. Tokens per watt-hour = tokens per second × 3600 ÷ "
            "the watts you measured at the wall for that node while it worked."]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="squawk.bench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(Path.home() / ".squawk.json"))
    ap.add_argument("--watts", nargs="*", default=[], help="node=watts pairs from your meter, e.g. base=310")
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--models", nargs="*", help="only these model ids")
    ap.add_argument("--out", default="bench", help="file name without extension")
    a = ap.parse_args(argv)
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8")) if Path(a.config).exists() else {}
    fleet = Fleet([Node(n["name"], n["url"], n.get("api_key", "")) for n in cfg.get("nodes", [])]
                  or [Node("this computer", "http://127.0.0.1:13305/api/v1")])
    fleet.refresh()
    watts = {k: float(v) for k, v in (w.split("=", 1) for w in a.watts)}
    rows = bench(fleet, watts, a.repeats, a.models)
    meta = {"when": time.strftime("%Y-%m-%d %H:%M"), "repeats": a.repeats, "host": platform.platform()}
    Path(a.out + ".json").write_text(json.dumps({"meta": meta, "results": rows}, indent=2), encoding="utf-8")
    Path(a.out + ".md").write_text(markdown(rows, meta), encoding="utf-8")
    print(markdown(rows, meta))


if __name__ == "__main__":
    main()
