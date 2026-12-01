#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
#
# One command for an AMD box (AMD Developer Cloud MI300X, a Strix Halo laptop, any Radeon/Instinct on Linux):
# speed + truth benchmarks through Lemonade, packed into one folder you can publish.
#
#   1. Install and start Lemonade on the box (lemonade-server.ai, Linux instructions), on port 13305.
#   2. Unzip Pitcher, cd into it, then:   bash amd-run.sh
#
# It pulls the same models the published NVIDIA runs used, records what AMD hardware answered (amd-smi / rocm-smi),
# runs `squawk.bench` (tokens/s, first token) and `squawk.truthbench` (135 fact questions, 4 modes, 96% target), and writes
# results-<host>-<date>/ with bench.md, truth.md, the raw .json files and gpu.txt. Nothing is uploaded anywhere.
set -euo pipefail
LEMONADE="${LEMONADE:-http://127.0.0.1:13305/api/v1}"
MODELS="${MODELS:-Qwen3-8B-GGUF Qwen3-4B-GGUF}"
OUT="results-$(hostname -s)-$(date +%Y%m%d-%H%M)"
mkdir -p "$OUT"

echo "== Lemonade at $LEMONADE"
curl -sf "$LEMONADE/models" >/dev/null || { echo "Lemonade is not answering at $LEMONADE. Start it first."; exit 1; }

echo "== AMD hardware"
{ (amd-smi static --asic --vram 2>/dev/null || true); (amd-smi metric --usage 2>/dev/null || true);
  (rocm-smi --showproductname --showmeminfo vram 2>/dev/null || true); uname -a; } > "$OUT/gpu.txt"
grep -iE "market|product|card series|gfx|vram total" "$OUT/gpu.txt" | head -8 || echo "(no amd-smi/rocm-smi found; NPU/iGPU-only boxes are fine)"

echo "== Models: $MODELS"
for m in $MODELS; do
  curl -sf -X POST "$LEMONADE/pull" -H 'Content-Type: application/json' -d "{\"model_name\":\"$m\"}" >/dev/null \
    && echo "  ready: $m" || echo "  could not pull $m through the API; pull it in Lemonade's app, then re-run"
done

CFG="$OUT/squawk.json"
printf '{"nodes":[{"name":"%s","url":"%s"}],"lookup":"ask"}\n' "$(hostname -s)" "$LEMONADE" > "$CFG"

echo "== Speed bench"
python3 -m squawk.bench --config "$CFG" --models $MODELS --out "$OUT/bench"
echo "== Truth bench (135 questions x 4 modes; about 30-45 minutes)"
python3 -m squawk.truthbench --config "$CFG" --out "$OUT/truth"

echo
echo "Done: $OUT/  (bench.md, truth.md, *.json, gpu.txt). Read them before you publish anything."
