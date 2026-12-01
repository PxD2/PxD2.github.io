# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""GPU telemetry (NVIDIA + AMD) and least-busy routing in The Lemonade Stand."""
from __future__ import annotations

import json
import time
import unittest

from squawk import gpu as G
from squawk import stand as ST
from squawk.hub import Hub
from squawk.nodes import Fleet, Node


class GpuTests(unittest.TestCase):
    def test_nvidia_smi(self):
        g = G.parse_nvidia("NVIDIA GeForce RTX 5080, 16303, 15204, 26\nNVIDIA GeForce RTX 5060 Ti, 16311, 11980, 0\n")
        self.assertEqual(g[0], {"vendor": "nvidia", "name": "NVIDIA GeForce RTX 5080", "vram_total_mb": 16303, "vram_used_mb": 15204, "util": 26})
        s = G.summary(g)
        self.assertEqual((s["name"], s["count"], s["vram_free_mb"]), ("NVIDIA GeForce RTX 5060 Ti", 2, 4331))

    def test_rocm_smi(self):
        out = json.dumps({"card0": {"Card Series": "Radeon RX 7900 XTX", "GPU use (%)": "12",
                                    "VRAM Total Memory (B)": str(24 * 1024 ** 3), "VRAM Total Used Memory (B)": str(6 * 1024 ** 3)}})
        g = G.parse_rocm_smi(out)
        self.assertEqual(g, [{"vendor": "amd", "name": "Radeon RX 7900 XTX", "vram_total_mb": 24576, "vram_used_mb": 6144, "util": 12}])

    def test_amd_smi(self):
        out = json.dumps([{"gpu": 0, "usage": {"gfx_activity": {"value": 40, "unit": "%"}},
                           "mem_usage": {"total_vram": {"value": 131072, "unit": "MB"}, "used_vram": {"value": 20000, "unit": "MB"}},
                           "asic": {"market_name": "AMD Instinct MI300X"}}])
        self.assertEqual(G.parse_amd_smi(out), [{"vendor": "amd", "name": "AMD Instinct MI300X", "vram_total_mb": 131072,
                                                 "vram_used_mb": 20000, "util": 40}])

    def test_bad_output_is_ignored(self):
        self.assertEqual(G.parse_nvidia("garbage"), [])
        self.assertEqual(G.parse_rocm_smi("not json"), [])
        self.assertEqual(G.parse_amd_smi("{}"), [])

    def test_gpu_rides_in_the_signed_beacon(self):
        gpu = {"vendor": "nvidia", "name": "RTX 5060 Ti", "vram_total_mb": 16311, "vram_used_mb": 2000, "vram_free_mb": 14311, "util": 5, "count": 1}
        b = ST.read_beacon("ABCD-2345", ST.make_beacon("ABCD-2345", "base2", gpu=gpu), "192.168.1.20")
        self.assertEqual(b["gpu"]["name"], "RTX 5060 Ti")
        j = json.loads(ST.make_beacon("ABCD-2345", "base2", gpu=gpu)); j["gpu"]["util"] = 0   # tampered after signing
        self.assertIsNone(ST.read_beacon("ABCD-2345", json.dumps(j).encode(), "192.168.1.20"))

    def test_work_goes_to_the_least_busy_card(self):
        a = Node("base1", "http://a/api/v1"); a.alive = True; a.models = ["Qwen3-8B-GGUF"]
        b = Node("base2", "http://b/api/v1"); b.alive = True; b.models = ["Qwen3-8B-GGUF"]
        now = time.time()
        a.gpu, a.gpu_seen = {"util": 95, "vram_free_mb": 600}, now      # busy rendering
        b.gpu, b.gpu_seen = {"util": 3, "vram_free_mb": 9000}, now
        f = Fleet([a, b])
        self.assertEqual(f.candidates("medium")[0][0].name, "base2")
        self.assertEqual([n.name for n, _ in f.spread("medium", 3)], ["base2", "base1", "base2"])  # idle card takes 2 of 3
        a.gpu_seen = b.gpu_seen = now - 120                               # stale telemetry is ignored
        self.assertEqual(a.load_penalty(), 0.0)

    def test_listener_records_the_gpu(self):
        hub = Hub({"nodes": []})
        lis = ST.Listener(hub, "ABCD-2345")
        gpu = {"vendor": "amd", "name": "Radeon 8060S", "vram_total_mb": 98304, "vram_used_mb": 1000, "vram_free_mb": 97304, "util": 1, "count": 1}
        lis.heard(ST.make_beacon("ABCD-2345", "strix", gpu=gpu), "10.0.0.9")
        n = hub.fleet.nodes[0]
        self.assertEqual(n.to_dict()["gpu"]["name"], "Radeon 8060S")


if __name__ == "__main__":
    unittest.main()
