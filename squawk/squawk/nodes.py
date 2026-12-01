# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Nodes and routing.

A node is any Lemonade (or OpenAI-compatible) server Squawk can reach: a laptop, a Pi,
a GPU workstation, a datacenter box. Squawk finds them, checks they are alive, learns
their models, and routes each job to the best live node with failover.

Nothing here knows about any particular network. Hosts come from the config file or
from a scan the user asks for.
"""
from __future__ import annotations

import concurrent.futures as cf
import re
import threading
import time
from dataclasses import dataclass, field

from .lemonade import Lemonade, LemonadeError

# Models that are not chat models
NOT_CHAT = re.compile(r"embed|whisper|kokoro|tts|stt|rerank|sd-|stable-diffusion|flux|sdxl", re.I)
STT = re.compile(r"whisper", re.I)
TTS = re.compile(r"kokoro|tts", re.I)
SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*[bB](?![a-z])")


def model_size_b(model: str) -> float:
    """Parameter count in billions from a model id like Qwen3-14B-GGUF; 0 when unknown."""
    m = SIZE.search(model.replace("_", "-"))
    return float(m.group(1)) if m else 0.0


# Job sizes Squawk understands. Each maps to a parameter range in billions.
TIERS = {"small": (0, 4.5), "medium": (4.5, 16), "large": (16, 10_000)}


@dataclass
class Node:
    name: str
    url: str
    api_key: str = ""
    weight: float = 1.0          # user preference; higher wins ties
    alive: bool = False
    models: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    last_error: str = ""
    checked: float = 0.0
    gpu: dict | None = None      # from nvidia-smi / amd-smi / rocm-smi, via the Stand beacon or the hub itself
    gpu_seen: float = 0.0

    def load_penalty(self) -> float:
        """Busy cards and full VRAM cost points, so work goes to the least busy GPU (fresh telemetry only)."""
        g = self.gpu
        if not g or time.time() - self.gpu_seen > 60:
            return 0.0
        free_gb = g.get("vram_free_mb", 0) / 1024
        return g.get("util", 0) * 3 - min(free_gb, 24) * 4 + (400 if free_gb < 0.5 else 0)

    @property
    def client(self) -> Lemonade:
        return Lemonade(self.url, self.api_key)

    def chat_models(self) -> list[str]:
        return [m for m in self.models if not NOT_CHAT.search(m)]

    def stt_model(self) -> str | None:
        return next((m for m in self.models if STT.search(m)), None)

    def tts_model(self) -> str | None:
        return next((m for m in self.models if TTS.search(m)), None)

    def to_dict(self) -> dict:
        return {"name": self.name, "url": self.url, "alive": self.alive, "models": self.models,
                "latency_ms": round(self.latency_ms, 1), "last_error": self.last_error,
                "gpu": self.gpu if self.gpu and time.time() - self.gpu_seen <= 60 else None}


class Fleet:
    def __init__(self, nodes: list[Node] | None = None):
        self.nodes: list[Node] = nodes or []
        self.lock = threading.Lock()

    # ---- health
    def check(self, node: Node) -> Node:
        t0 = time.perf_counter()
        try:
            node.models = node.client.models(timeout=3)
            node.alive = True
            node.last_error = ""
        except LemonadeError as e:
            node.alive = False
            node.last_error = str(e)[:200]
        node.latency_ms = (time.perf_counter() - t0) * 1000
        node.checked = time.time()
        return node

    def refresh(self) -> list[Node]:
        with cf.ThreadPoolExecutor(max_workers=16) as ex:
            list(ex.map(self.check, self.nodes))
        return self.nodes

    def add(self, name: str, url: str, api_key: str = "", weight: float = 1.0) -> Node:
        with self.lock:
            for n in self.nodes:
                if n.url.rstrip("/") == url.rstrip("/"):
                    return n
            n = Node(name=name, url=url, api_key=api_key, weight=weight)
            self.nodes.append(n)
            return n

    # ---- discovery: probe hosts the user names (a list, or a /24 prefix like 192.168.1)
    def scan(self, hosts: list[str], port: int = 13305, path: str = "/api/v1") -> list[Node]:
        def probe(h: str):
            n = Node(name=h, url=f"http://{h}:{port}{path}")
            self.check(n)
            return n if n.alive else None

        targets: list[str] = []
        for h in hosts:
            if re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", h):
                targets += [f"{h}.{i}" for i in range(1, 255)]
            else:
                targets.append(h)
        found = []
        with cf.ThreadPoolExecutor(max_workers=64) as ex:
            for n in ex.map(probe, targets):
                if n:
                    found.append(self.add(n.name, n.url))
        for n in found:
            self.check(n)
        return found

    # ---- routing
    def candidates(self, tier: str = "medium", need: str = "chat") -> list[tuple[Node, str]]:
        """Live (node, model) pairs for a job, best first."""
        lo, hi = TIERS.get(tier, TIERS["medium"])
        out: list[tuple[float, Node, str]] = []
        for n in self.nodes:
            if not n.alive:
                continue
            if need == "stt":
                m = n.stt_model()
                if m:
                    out.append((n.weight * 1000 - n.latency_ms - n.load_penalty(), n, m))
                continue
            if need == "tts":
                m = n.tts_model()
                if m:
                    out.append((n.weight * 1000 - n.latency_ms - n.load_penalty(), n, m))
                continue
            for m in n.chat_models():
                s = model_size_b(m)
                fits = lo <= s < hi
                # prefer models in the tier; then closest size; then node weight and latency
                score = ((10_000 if fits else 0) - abs(s - (lo + min(hi, 70)) / 2) * 10 + n.weight * 100 - n.latency_ms / 10
                         - n.load_penalty())         # then the least busy GPU with room (memory pyramid rung 0: VRAM)
                out.append((score, n, m))
        out.sort(key=lambda x: x[0], reverse=True)
        return [(n, m) for _, n, m in out]

    def spread(self, tier: str, k: int) -> list[tuple[Node, str]]:
        """k (node, model) slots for parallel samples: one per live node that has a model inside the tier,
        round-robin, so two GPUs each take a share. Falls back to the single best candidate."""
        lo, hi = TIERS.get(tier, TIERS["medium"])
        best: dict[str, tuple[Node, str]] = {}
        for n, m in self.candidates(tier, "chat"):
            if n.name not in best and lo <= model_size_b(m) < hi:
                best[n.name] = (n, m)
        pool = list(best.values()) or self.candidates(tier, "chat")[:1]
        return [pool[i % len(pool)] for i in range(k)] if pool else []

    def run(self, need: str, fn, tier: str = "medium", tries: int = 3):
        """Call fn(node, model) on the best candidate, failing over to the next ones."""
        errors = []
        for node, model in self.candidates(tier, need)[:tries]:
            try:
                return node, model, fn(node, model)
            except LemonadeError as e:
                node.alive = False
                node.last_error = str(e)[:200]
                errors.append(f"{node.name}: {e}")
        raise LemonadeError("no live node could do this job" + (": " + " | ".join(errors) if errors else ""))
