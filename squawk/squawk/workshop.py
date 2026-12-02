# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""The workshop: hand real work to the offline models by voice, primed with your own notes.

    "workshop: write the patrol AI spec for the training map"
    "work on the web site: make a pricing section in HTML"
    "open the coder"          load a model on a GPU that has room for it
    "what models are open"    "workshop status"

A task picks its project from your notes ("CUE - <project>.md" primers and the library), picks a model by the
kind of work (code, writing, deep), runs on whichever bench (a Lemonade or Ollama server) is free and has GPU
room, writes the finished work as a Markdown note in your vault, and the handheld reads back a short summary.
If the local model can't finish it well, it says so and offers to pass the task, with its draft, to a stronger
AI through the relay, so that AI starts from the draft instead of from nothing.

Config (Squawk config or local.json):
    "workshop": {
      "benches":  [{"name": "this-pc", "url": "http://127.0.0.1:13305/api/v1", "kind": "lemonade", "local_gpu": true},
                   {"name": "this-pc-ollama", "url": "http://127.0.0.1:11434", "kind": "ollama", "local_gpu": true}],
      "profiles": {"code":  [["this-pc-ollama", "qwen2.5-coder:latest"], ["this-pc", "Qwen3-8B-GGUF"]],
                   "write": [["this-pc-ollama", "qwen2.5:14b"], ["this-pc", "Qwen3-8B-GGUF"]],
                   "deep":  [["this-pc-ollama", "gpt-oss:20b"], ["this-pc", "Qwen3-8B-GGUF"]]},
      "cue_dir":  "C:/vault/Brain",          "out_dir": "C:/vault/Workshop",
      "projects": {"Web": {"aliases": ["web site", "website"]}}
    }
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import sitrep as SR

THINK = re.compile(r"<think>.*?</think>", re.S)
CODE = re.compile(r"\b(code|coding|script|python|function|bug|html|css|javascript|js|json|blueprints?|c\+\+|cpp|"
                  r"shader|class|api|regex|sql|batch file|powershell|program|unreal script|plugin|endpoint)\b", re.I)
DEEP = re.compile(r"\b(think hard|deep|big model|carefully|thorough)\b", re.I)
TRIGGER = re.compile(r"^\W*(?:workshop|work order|work on|offline|have the (?:local |offline )?models?)\b[\s,:-]*(?P<rest>.*)$",
                     re.I | re.S)
OPEN = re.compile(r"^\W*(?:open|load|warm up|spin up)\s+(?:up\s+)?(?:the\s+)?(?P<m>[\w .:+-]+?)(?:\s+models?)?\W*$", re.I)
LIST = re.compile(r"\b(what|which)\b.*\bmodels?\b.*\b(open|loaded|available|have|running)\b", re.I)
STATUS = re.compile(r"\bworkshop\b.*\b(status|done|ready|finished|doing)\b|\bis the (task|work) done\b", re.I)
HELP = re.compile(r"^\s*NEEDS HELP:\s*(.+)$", re.I | re.M)
CLOUD = re.compile(r":cloud\b|-cloud\b", re.I)
SIZE_B = re.compile(r"(\d+(?:\.\d+)?)\s*b\b", re.I)

SYSTEM = ("You are the workshop: an offline assistant that does real work for the owner and their family. "
          "Use the project notes below: they are how things are done here, so follow their names, tools and "
          "decisions. Produce the finished work itself (code, design document, plan, page, copy), not a description "
          "of it. Use Markdown with headings; put code in fenced blocks. Be specific and complete. If the task needs "
          "something you don't have (the internet, files you can't see, or it is beyond you), still give your best "
          "draft, then end with one line exactly: NEEDS HELP: <one short reason>.")


def strip_names(text: str, names: list[str]) -> str:
    """'Rex, workshop: x' -> 'workshop: x' (the handheld's own names in front are not part of the task)."""
    t = text.strip()
    for _ in range(3):
        low = t.lower()
        for n in sorted(names, key=len, reverse=True):
            if low.startswith(n.lower()):
                rest = t[len(n):]
                if not rest or not rest[0].isalnum():
                    t = rest.lstrip(" ,:;.!-")
                    break
        else:
            break
    return t


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _summary(md: str, n: int = 2) -> str:
    """The first sentences of the prose, without code or Markdown, for speaking."""
    prose = re.sub(r"```.*?```", " ", md, flags=re.S)
    prose = HELP.sub("", prose)
    lines = [ln for ln in prose.splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "|", "---"))]
    text = re.sub(r"[*_`>\[\]]|^\s*[-+]\s+|^\s*\d+\.\s+", "", " ".join(x.strip() for x in lines), flags=re.M)
    parts = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text).strip())
    out = " ".join(parts[:n]).strip()
    return out[:300]


class Bench:
    """One model server: Lemonade (OpenAI-style /api/v1) or Ollama (native /api, so the context size can be set)."""

    def __init__(self, d: dict):
        self.name, self.url = d["name"], d["url"].rstrip("/")
        self.kind = d.get("kind", "lemonade")
        self.key = d.get("api_key", "")
        self.local_gpu = bool(d.get("local_gpu"))
        self.ctx = int(d.get("num_ctx", 8192))
        self.ctx_chars = int(d.get("context_chars", 0))      # trim the notes for a server with a short context
        self.max_tokens = int(d.get("max_tokens", 0))
        self.think = bool(d.get("think", True))
        self.busy = 0

    def _get(self, path: str, timeout: float = 1.2) -> dict:      # LAN: a machine that is up answers fast
        req = urllib.request.Request(self.url + path, headers={"Authorization": f"Bearer {self.key}"} if self.key else {})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def _post(self, path: str, body: dict, timeout: float) -> dict:
        h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {self.key}"} if self.key else {})}
        req = urllib.request.Request(self.url + path, json.dumps(body).encode(), h)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def models(self) -> dict[str, float]:
        """{model: size in GB (0 when unknown)}; offline models only. Raises OSError when the bench is down."""
        if self.kind == "ollama":
            out = {}
            for m in self._get("/api/tags").get("models", []):
                if CLOUD.search(m.get("name", "")) or not m.get("size"):
                    continue
                out[m["name"]] = round(m["size"] / 1e9, 1)
            return out
        return {m["id"]: float(m.get("size") or 0) for m in self._get("/models").get("data", [])}

    def loaded(self) -> set[str]:
        try:
            if self.kind == "ollama":
                return {m["name"] for m in self._get("/api/ps").get("models", [])}
            h = self._get("/health")
            return {m.get("model_name", "") for m in h.get("all_models_loaded", [])} | {h.get("model_loaded") or ""}
        except (OSError, ValueError):
            return set()

    def chat(self, model: str, messages: list[dict], max_tokens: int = 3000, think: bool = True,
             timeout: float = 900) -> str:
        if self.kind == "ollama":
            j = self._post("/api/chat", {"model": model, "messages": messages, "stream": False, "keep_alive": "5m",
                                         "options": {"num_ctx": self.ctx, "num_predict": max_tokens}}, timeout)
            text = (j.get("message") or {}).get("content", "")
        else:
            if not think and "qwen3" in model.lower() and "instruct" not in model.lower():
                messages = messages[:-1] + [{**messages[-1], "content": messages[-1]["content"] + " /no_think"}]
            j = self._post("/chat/completions", {"model": model, "messages": messages, "max_tokens": max_tokens,
                                                 "temperature": 0.4, "stream": False}, timeout)
            text = ((j.get("choices") or [{}])[0].get("message") or {}).get("content", "") or ""
        return THINK.sub("", text).strip()

    def warm(self, model: str) -> None:
        if self.kind == "ollama":
            self._post("/api/generate", {"model": model, "prompt": "", "keep_alive": "10m"}, 300)
        else:
            self._post("/load", {"model_name": model}, 300)


class Workshop:
    def __init__(self, cfg: dict, library=None, gpu_free_gb=None, names: list[str] | None = None):
        """library(): a squawk.library.Library or None.  gpu_free_gb(): free VRAM of this computer's GPU, or None."""
        self.cfg = cfg
        self.benches = [Bench(b) for b in cfg.get("benches", [])]
        self.profiles = cfg.get("profiles", {})
        self.library = library or (lambda: None)
        self.gpu_free_gb = gpu_free_gb or (lambda: None)
        self.names = names or []
        self.out_dir = Path(cfg.get("out_dir") or Path.home() / "Workshop")
        self.news_path = Path(cfg.get("news_file") or self.out_dir / ".workshop_news.json")   # shared across hubs
        self.running: dict[int, dict] = {}
        self.done: list[dict] = []
        self.offer: dict[str, str] = {}          # client -> text to pass on to the stronger AI on "yes"
        self._n = 0
        self._lock = threading.Lock()

    # ---- what a spoken line asks for
    def handle(self, text: str, client: str = "local") -> dict | None:
        t = strip_names(text, self.names)
        if STATUS.search(t):
            return self._reply(self.status())
        if LIST.search(t):
            return self._reply(self.list_models())
        m = TRIGGER.match(t)
        if m:
            rest = m.group("rest").strip()
            if not rest:
                return self._reply("What should the workshop do? Say workshop, then the task.")
            return self._reply(self.start(rest, client), started=True)
        m = OPEN.match(t)
        if m and self._find_model(m.group("m")):
            return self._reply(self.open_model(m.group("m")))
        return None

    @staticmethod
    def _reply(text: str, **kw) -> dict:
        return {"answer": text, "node": "workshop", "model": "", "seconds": 0, "tokens_per_second": 0, **kw}

    # ---- projects and notes
    def projects(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        cue = self.cfg.get("cue_dir")
        if cue:
            for p in sorted(Path(cue).glob("CUE - *.md")):
                name = re.sub(r"\s+\d+(\.\d+)+$", "", p.stem[6:]).strip()       # "Mud for Blood 1.1.23" -> "Mud for Blood"
                out.setdefault(name, {"aliases": [], "cue": []})["cue"].append(str(p))
        for name, d in (self.cfg.get("projects") or {}).items():
            e = out.setdefault(name, {"aliases": [], "cue": []})
            e["aliases"] = list(d.get("aliases", []))
            e["cue"] += [d["cue"]] if d.get("cue") else []
        return out

    def pick_project(self, task: str) -> str | None:
        t = f" {_norm(task)} "
        best, score = None, 0
        for name, d in self.projects().items():
            for label in [name] + d["aliases"]:
                n = _norm(label)
                if n and f" {n} " in t and len(n) > score:
                    best, score = name, len(n)
        return best

    def context(self, project: str | None, task: str, limit: int = 9000) -> tuple[str, list[str]]:
        parts, sources = [], []
        if project:
            d = self.projects().get(project, {})
            for path in sorted(d.get("cue", []), key=lambda p: Path(p).stat().st_mtime if Path(p).exists() else 0,
                               reverse=True)[:1]:                              # the newest primer for the project
                try:
                    parts.append(f"[Project primer: {Path(path).stem}]\n" + Path(path).read_text(encoding="utf-8",
                                                                                              errors="replace")[:4000])
                    sources.append(path)
                except OSError:
                    pass
        lib = self.library()
        if lib:
            for h in lib.search(f"{project or ''} {task}", 6):
                piece = f"[{h['title']}]\n{h['text']}"
                if sum(map(len, parts)) + len(piece) > limit:
                    break
                parts.append(piece)
                if h["path"] not in sources:
                    sources.append(h["path"])
        return "\n\n".join(parts), sources

    # ---- models
    def kind(self, task: str) -> str:
        if DEEP.search(task) and "deep" in self.profiles:
            return "deep"
        if CODE.search(task) and "code" in self.profiles:
            return "code"
        return "write" if "write" in self.profiles else next(iter(self.profiles), "write")

    def _fits(self, bench: Bench, model: str, size_gb: float) -> bool:
        """GPU only: a model goes on this computer's card only if it is already loaded or there is room for it."""
        if not bench.local_gpu or not size_gb or model in bench.loaded():
            return True
        free = self.gpu_free_gb()
        return free is None or free >= size_gb * 1.1 + 1.0

    def candidates(self, kind: str) -> list[tuple[Bench, str]]:
        by = {b.name: b for b in self.benches}
        out = []
        for bname, model in self.profiles.get(kind, []):
            b = by.get(bname)
            if not b:
                continue
            try:
                ms = b.models()
            except (OSError, ValueError):
                continue
            if model in ms and self._fits(b, model, ms[model]):
                out.append((b, model))
        out.sort(key=lambda x: x[0].busy)             # pool: the free bench first, keeping the profile's order
        return out

    def _find_model(self, words: str) -> tuple[Bench, str, float] | None:
        want = [w for w in _norm(words).split() if w not in ("the", "a", "model", "up")]
        if not want:
            return None
        for b in self.benches:
            try:
                ms = b.models()
            except (OSError, ValueError):
                continue
            for m, size in ms.items():
                n = _norm(m)
                if all(w in n for w in want):
                    return b, m, size
        return None

    def open_model(self, words: str) -> str:
        hit = self._find_model(words)
        if not hit:
            return f"I don't have an offline model called {words}."
        b, m, size = hit
        if not self._fits(b, m, size):
            free = self.gpu_free_gb()
            return (f"{m} needs about {size:.0f} gigabytes and {b.name}'s GPU has {free:.1f} free, so I won't push it "
                    f"onto the CPU. Close something on the GPU or bring the other base online.")
        threading.Thread(target=self._warm, args=(b, m), daemon=True).start()
        return f"Opening {m} on {b.name}."

    def _warm(self, b: Bench, m: str) -> None:
        try:
            b.warm(m)
        except (OSError, ValueError) as e:
            self._say(f"{m} did not open on {b.name}: {str(e)[:80]}")

    def list_models(self) -> str:
        said = []
        for b in self.benches:
            try:
                ms = b.models()
            except (OSError, ValueError):
                said.append(f"{b.name} is not answering")
                continue
            up = b.loaded() & set(ms)
            said.append(f"{b.name} has {len(ms)} models" + (f", open now: {', '.join(sorted(up))}" if up else ""))
        return ". ".join(said) + "." if said else "No workshop benches are set up."

    # ---- tasks
    def start(self, task: str, client: str = "local") -> str:
        project = self.pick_project(task)
        kind = self.kind(task)
        with self._lock:
            self._n += 1
            jid = self._n
            self.running[jid] = {"task": task, "project": project, "kind": kind, "client": client, "t": time.time()}
        self._publish()
        SR.event("workshop", f"started: {task}", project=project or "", model_kind=kind)
        threading.Thread(target=self._run, args=(jid,), daemon=True).start()
        where = f" on {project}" if project else ""
        return f"On it. The workshop is doing that{where} with the {kind} model. I'll tell you when it's done."

    def _run(self, jid: int) -> None:
        job = self.running[jid]
        try:
            notes, sources = self.context(job["project"], job["task"])
            msgs = [{"role": "system", "content": SYSTEM + ("\n\n" + notes if notes else "")},
                    {"role": "user", "content": job["task"]}]
            errors, out, used = [], "", None
            for b, m in self.candidates(job["kind"]):
                b.busy += 1
                use = msgs
                if b.ctx_chars and notes:
                    use = [{"role": "system", "content": SYSTEM + "\n\n" + notes[:b.ctx_chars]}, msgs[-1]]
                try:
                    out = b.chat(m, use, max_tokens=b.max_tokens or int(self.cfg.get("max_tokens", 3000)), think=b.think)
                    used = (b, m)
                    break
                except (OSError, ValueError) as e:
                    errors.append(f"{b.name}: {str(e)[:80]}")
                finally:
                    b.busy -= 1
            if not used or not out:
                raise OSError("; ".join(errors) or "no bench had a model with room on its GPU")
            path = self._save(job, out, used, sources)
            need = HELP.search(out)
            said = f"Workshop done{' on ' + job['project'] if job['project'] else ''}: {_summary(out)}"
            if "```" in out and len(_summary(out)) < 40:
                said = f"Workshop done: the code is written, {out.count(chr(10)) + 1} lines."
            said += " It's in the Workshop notes."
            if need:
                said += f" The local model says it needs help: {need.group(1).strip()[:120]}. Want me to ask Claude?"
                self.offer[job["client"]] = (f"Please review and finish this workshop task. Task: {job['task']}. "
                                             f"The local draft is in the vault: {path}")
            self.done.append({**job, "path": str(path), "model": used[1], "bench": used[0].name,
                              "seconds": round(time.time() - job["t"]), "needs_help": bool(need)})
            self._say(said)
            SR.event("workshop", f"done: {job['task'][:80]} ({used[1]} on {used[0].name})", file=path.name)
        except Exception as e:  # noqa: BLE001 - say it, don't lose it
            SR.event("workshop", f"failed: {job['task'][:80]}: {str(e)[:100]}")
            self._say(f"The workshop could not finish {job['task'][:60]}: {str(e)[:120]}")
        finally:
            self.running.pop(jid, None)
            self._publish()

    def _publish(self) -> None:
        SR.presence(f"work:workshop-{os.getpid()}", {"label": "Workshop", "running": [
            {"task": j["task"], "kind": j["kind"], "t": j["t"]} for j in list(self.running.values())]})

    def _save(self, job: dict, out: str, used: tuple[Bench, str], sources: list[str]) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H%M")
        title = re.sub(r"[^\w .-]+", "", job["task"])[:60].strip() or "task"
        name = f"{stamp} {job['project'] + ' - ' if job['project'] else ''}{title}.md"
        path = self.out_dir / name
        links = "\n".join(f"- [[{Path(s).stem}]]" for s in sources) or "- (none)"
        path.write_text(
            "---\ntype: workshop\n"
            f"project: {job['project'] or ''}\nkind: {job['kind']}\nmodel: {used[1]}\nbench: {used[0].name}\n"
            f"date: {time.strftime('%Y-%m-%d %H:%M')}\nseconds: {round(time.time() - job['t'])}\n---\n\n"
            f"# {job['task']}\n\n{out}\n\n## Notes it worked from\n{links}\n", encoding="utf-8")
        return path

    def status(self) -> str:
        said = [f"working on {j['task'][:50]} for {int(time.time() - j['t'])} seconds" for j in self.running.values()]
        if self.done:
            d = self.done[-1]
            said.append(f"last done: {d['task'][:50]}, with {d['model']} on {d['bench']} in {d['seconds']} seconds")
        return ("The workshop is " + "; ".join(said) + ".") if said else "The workshop is idle."

    @property
    def news(self) -> list[str]:
        try:
            return json.loads(self.news_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _say(self, text: str) -> None:
        with self._lock:
            self.news_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.news_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.news + [text]), encoding="utf-8")
            tmp.replace(self.news_path)

    def take_news(self) -> list[str]:
        with self._lock:
            out = self.news
            if out:
                try:
                    self.news_path.unlink()
                except OSError:
                    pass
        return out
