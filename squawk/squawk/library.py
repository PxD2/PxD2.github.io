# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""A local library for the handheld: your own notes (Markdown/text folders, such as an Obsidian vault), searched
on this computer before it answers, so it explains things the way you do them. Nothing leaves the machine.

    python -m squawk.library build  "C:/path/to/notes" [more folders]     # index (fast to re-run; only changes)
    python -m squawk.library search "how do I restart the node"           # what it would read

Search is plain keyword ranking (BM25) over note sections, so it is quick on a Pi and needs no model or GPU.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path

INDEX = Path.home() / ".squawk_library.json"
EXTS = {".md", ".txt"}
SKIP_DIRS = {".obsidian", ".git", ".trash", "node_modules", "__pycache__"}
CHUNK = 1200
STOP = set("a an the is are was were of in on at to and or for with by from as it its this that be been has have had "
           "do does did i you he she we they me my your our what which who how when where why can will would should "
           "about into than then so if not no yes just also there here".split())


def words(t: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9_.-]*", t.lower()) if w not in STOP and len(w) > 1]


def chunks(path: Path, text: str) -> list[dict]:
    """Split a note at its headings, then into pieces of about CHUNK characters."""
    title = path.stem
    out, head, buf = [], title, []
    for line in text.splitlines():
        if line.startswith("#"):
            if buf:
                out.append((head, "\n".join(buf)))
            head, buf = f"{title} > {line.lstrip('#').strip()}", []
        else:
            buf.append(line)
    if buf:
        out.append((head, "\n".join(buf)))
    res = []
    for h, body in out:
        body = body.strip()
        for i in range(0, max(1, len(body)), CHUNK):
            piece = body[i:i + CHUNK].strip()
            if piece:
                res.append({"title": h, "path": str(path), "text": piece})
    return res


class Library:
    def __init__(self, data: dict | None = None):
        self.data = data or {"roots": [], "files": {}, "chunks": []}
        self._prep()

    def _prep(self):
        self.tf = [Counter(words(c["title"] + " " + c["text"])) for c in self.data["chunks"]]
        self.lens = [sum(t.values()) for t in self.tf]
        self.avg = (sum(self.lens) / len(self.lens)) if self.lens else 1
        df = Counter()
        for t in self.tf:
            df.update(t.keys())
        n = len(self.tf) or 1
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}

    @classmethod
    def load(cls, path: Path = INDEX) -> "Library | None":
        try:
            return cls(json.loads(Path(path).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def build(self, roots: list[str], max_mb: float = 2.0) -> dict:
        """(Re)index the folders; unchanged files are reused."""
        old = {c["path"]: [] for c in self.data["chunks"]}
        for c in self.data["chunks"]:
            old[c["path"]].append(c)
        files, out, seen = {}, [], 0
        for root in roots:
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")]
                for fn in fns:
                    p = Path(dp) / fn
                    if p.suffix.lower() not in EXTS:
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if st.st_size > max_mb * 1e6:
                        continue
                    key, sig = str(p), [st.st_mtime, st.st_size]
                    seen += 1
                    if self.data["files"].get(key) == sig and key in old:
                        out.extend(old[key])
                    else:
                        try:
                            out.extend(chunks(p, p.read_text(encoding="utf-8", errors="replace")))
                        except OSError:
                            continue
                    files[key] = sig
        self.data = {"roots": roots, "files": files, "chunks": out, "built": int(time.time())}
        self._prep()
        return {"files": seen, "sections": len(out)}

    def save(self, path: Path = INDEX) -> None:
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(self.data), encoding="utf-8")
        tmp.replace(path)

    def search(self, q: str, k: int = 3) -> list[dict]:
        qs = words(q)
        if not qs or not self.tf:
            return []
        k1, b = 1.4, 0.75
        scored = []
        for i, tf in enumerate(self.tf):
            s = 0.0
            for w in qs:
                f = tf.get(w)
                if f:
                    s += self.idf.get(w, 0) * f * (k1 + 1) / (f + k1 * (1 - b + b * self.lens[i] / self.avg))
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        return [{**self.data["chunks"][i], "score": round(s, 2)} for s, i in scored[:k]]


def context(lib: "Library | None", q: str, k: int = 3, limit: int = 3000) -> str:
    """Notes to put in front of the model, or '' when nothing matches."""
    if not lib:
        return ""
    hits = lib.search(q, k)
    if not hits:
        return ""
    parts, n = [], 0
    for h in hits:
        piece = f"[{h['title']}]\n{h['text']}"
        if n + len(piece) > limit:
            break
        parts.append(piece)
        n += len(piece)
    return ("Notes from your own library (use them when they answer the question; they show how things are done "
            "here):\n\n" + "\n\n".join(parts))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="squawk.library", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["build", "search", "stats"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--index", default=str(INDEX))
    a = ap.parse_args(argv)
    lib = Library.load(Path(a.index)) or Library()
    if a.action == "build":
        roots = a.args or lib.data.get("roots") or []
        if not roots:
            ap.error("give one or more folders")
        t = time.time()
        r = lib.build(roots)
        lib.save(Path(a.index))
        print(f"indexed {r['files']} notes into {r['sections']} sections in {time.time() - t:.1f} s -> {a.index}")
    elif a.action == "search":
        for h in lib.search(" ".join(a.args), 5):
            print(f"{h['score']:6.2f}  {h['title']}  ({h['path']})\n        {h['text'][:160]!r}")
    else:
        print(f"{len(lib.data['files'])} notes, {len(lib.data['chunks'])} sections, roots: {lib.data.get('roots')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
