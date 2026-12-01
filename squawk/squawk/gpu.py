# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""GPU telemetry for The Lemonade Stand: one reader for NVIDIA and AMD.

Each machine reports its card's name, VRAM and load (nvidia-smi on NVIDIA; amd-smi or rocm-smi on AMD
with ROCm). The hub uses it to send work to the least busy card that has room, the first rung of the
memory pyramid: keep the model in VRAM, and move the work rather than spilling to CPU, RAM or disk.
Nothing here needs a driver SDK or a Python package: it only runs the vendor's own command-line tool.
"""
from __future__ import annotations

import json
import shutil
import subprocess


def _run(cmd: list[str], timeout: float = 4.0) -> str | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def parse_nvidia(out: str) -> list[dict]:
    """nvidia-smi --query-gpu=name,memory.total,memory.used,utilization.gpu --format=csv,noheader,nounits"""
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            gpus.append({"vendor": "nvidia", "name": parts[0][:48], "vram_total_mb": int(float(parts[1])),
                         "vram_used_mb": int(float(parts[2])), "util": int(float(parts[3]))})
        except ValueError:
            continue
    return gpus


def _num(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dict):
        return _num(v.get("value"))
    if isinstance(v, str):
        s = "".join(c for c in v if c.isdigit() or c == ".")
        return float(s) if s else None
    return None


def parse_rocm_smi(out: str) -> list[dict]:
    """rocm-smi --showproductname --showuse --showmeminfo vram --json"""
    try:
        j = json.loads(out)
    except json.JSONDecodeError:
        return []
    gpus = []
    for key, card in j.items():
        if not str(key).lower().startswith("card") or not isinstance(card, dict):
            continue
        get = lambda *names: next((card[k] for k in card for n in names if n.lower() in k.lower()), None)  # noqa: E731
        total, used = _num(get("VRAM Total Memory")), _num(get("VRAM Total Used Memory"))
        util = _num(get("GPU use"))
        name = get("Card Series", "Card SKU", "Card model") or "AMD GPU"
        if total is None:
            continue
        mb = 1024 * 1024 if total > 1e6 else 1                     # rocm-smi reports bytes
        gpus.append({"vendor": "amd", "name": str(name)[:48], "vram_total_mb": int(total / mb),
                     "vram_used_mb": int((used or 0) / mb), "util": int(util or 0)})
    return gpus


def parse_amd_smi(out: str) -> list[dict]:
    """amd-smi metric --usage --mem-usage --json (and static --asic for the name when available)"""
    try:
        j = json.loads(out)
    except json.JSONDecodeError:
        return []
    items = j if isinstance(j, list) else j.get("gpu_data", [j]) if isinstance(j, dict) else []
    gpus = []
    for g in items:
        if not isinstance(g, dict):
            continue
        usage, mem = g.get("usage") or {}, g.get("mem_usage") or {}
        total, used = _num(mem.get("total_vram")), _num(mem.get("used_vram"))
        if total is None:
            continue
        gpus.append({"vendor": "amd", "name": str((g.get("asic") or {}).get("market_name") or "AMD GPU")[:48],
                     "vram_total_mb": int(total), "vram_used_mb": int(used or 0), "util": int(_num(usage.get("gfx_activity")) or 0)})
    return gpus


def read() -> list[dict]:
    """This machine's GPUs, or [] when no vendor tool is installed."""
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,utilization.gpu", "--format=csv,noheader,nounits"])
    if out:
        g = parse_nvidia(out)
        if g:
            return g
    out = _run(["amd-smi", "metric", "--usage", "--mem-usage", "--json"])
    if out:
        g = parse_amd_smi(out)
        if g:
            return g
    out = _run(["rocm-smi", "--showproductname", "--showuse", "--showmeminfo", "vram", "--json"])
    return parse_rocm_smi(out) if out else []


def summary(gpus: list[dict]) -> dict | None:
    """One line per machine for the beacon and the fleet panel: the card with the most free VRAM."""
    if not gpus:
        return None
    best = max(gpus, key=lambda g: g["vram_total_mb"] - g["vram_used_mb"])
    return {**best, "count": len(gpus), "vram_free_mb": max(0, best["vram_total_mb"] - best["vram_used_mb"])}
