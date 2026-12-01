# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Work orders: what goes to a stronger AI when you say "ask <agent> ..." is a complete, self-contained order,
not the raw words a speech recognizer heard.

An order carries: your exact words; a clear goal, steps and "done when" written by the local model; the project
and its primer note; the local draft if the workshop already started; the notes that matter (as paths, so the
other AI reads only what it needs); the machines that are up right now with their free GPU memory and the rules
for using them; and where to put the results. It is saved as a Markdown note any AI can pick up, and the same text
goes through the relay. The local model does the cheap part (cleaning up the request, finding the notes, the
first draft); the stronger AI spends its effort on the hard part.

    "orders": {"dir": "C:/vault/Workshop/Orders", "results": "C:/vault/Workshop",
               "machines": ["pc1: RTX 4090 24 GB, 16 cores - renders and models"],
               "rules": ["GPU for compute and rendering, never the CPU", "one job at a time"]}
"""
from __future__ import annotations

import re
import time
from pathlib import Path

CLEAN = ("Rewrite this spoken request as a work order for a capable AI agent. Keep the speaker's intent exactly; "
         "fix speech-recognition slips. Never add requirements, rules or interpretations that were not spoken. "
         "Reply in this form only:\nGOAL: <one line>\nSTEPS:\n- <3 to 7 concrete steps>\n"
         "DONE WHEN: <one line a person could check>")


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


class Orders:
    def __init__(self, cfg: dict, hub):
        self.cfg = cfg
        self.hub = hub
        self.dir = Path(cfg.get("dir") or Path.home() / "Workshop" / "Orders")

    # ---- the pieces
    def cleaned(self, text: str) -> str:
        if not self.cfg.get("clean", True) or len(text.split()) < 10:   # short asks go as spoken: nothing to clean
            return ""
        try:
            out = self.hub._small_chat([{"role": "system", "content": CLEAN},
                                        {"role": "user", "content": text + " /no_think"}], max_tokens=260)
        except Exception:  # noqa: BLE001 - the raw words still make an order
            return ""
        return out.strip() if "GOAL:" in out else ""

    def compute(self) -> list[str]:
        lines = []
        for n in getattr(self.hub.fleet, "nodes", []):
            g = n.gpu or {}
            free = f", {g['vram_free_mb'] / 1024:.1f} GB of {g['vram_total_mb'] / 1024:.0f} GB GPU memory free" \
                if g.get("vram_total_mb") else ""
            lines.append(f"{n.name}: {'up' if n.alive else 'down'}{free}; models: {', '.join(n.chat_models()[:4]) or 'none'}")
        ws = getattr(self.hub, "workshop", None)
        for b in (ws.benches if ws else []):
            try:
                ms = b.models()
                up = sorted(b.loaded() & set(ms))
                lines.append(f"{b.name} (workshop): up, {len(ms)} offline models" + (f", loaded: {', '.join(up)}" if up else ""))
            except (OSError, ValueError):
                lines.append(f"{b.name} (workshop): not answering")
        cat = self.hub.jobs.catalog() if getattr(self.hub, "jobs", None) else {}
        if cat:
            lines.append("voice jobs: " + ", ".join(sorted({j["agent"] for j in cat.values()})) +
                         f" ({len(cat)} jobs: " + ", ".join(list(cat)[:8]) + ")")
        return lines + list(self.cfg.get("machines", []))

    def notes(self, text: str, project: str | None) -> tuple[list[str], str]:
        paths, primer = [], ""
        ws = getattr(self.hub, "workshop", None)
        if ws and project:
            cues = ws.projects().get(project, {}).get("cue", [])
            if cues:
                primer = max(cues, key=lambda p: Path(p).stat().st_mtime if Path(p).exists() else 0)
        lib = self.hub._library() if hasattr(self.hub, "_library") else None
        from .library import words
        if lib and len(words(text)) >= 3:                 # too few real words: any "related" note is a guess
            hits = lib.search(f"{project or ''} {text}", 8)
            top = hits[0]["score"] if hits else 0
            for h in hits:
                if h["score"] < top * 0.5:
                    break
                if h["path"] not in paths and h["path"] != primer:
                    paths.append(h["path"])
        return paths[:6], primer

    # ---- the order
    def build(self, text: str, client: str = "") -> dict:
        ws = getattr(self.hub, "workshop", None)
        project = ws.pick_project(text) if ws else None
        draft = None
        m = re.search(r"local draft is in the vault: (.+?\.md)", text)
        if m:
            draft = m.group(1)
        clean = self.cleaned(text)
        paths, primer = self.notes(text, project)
        stamp = time.strftime("%Y-%m-%d %H%M")
        rules = self.cfg.get("rules") or ["Use the GPU for compute and rendering, never the CPU",
                                          "One job at a time, in order", "Keep private work private"]
        results = self.cfg.get("results") or (str(ws.out_dir) if ws else "")
        md = [f"# Work order {stamp}" + (f" - {project}" if project else ""), "",
              f"**Spoken:** \"{_clip(text, 600)}\"", ""]
        md += [clean, ""] if clean else [f"GOAL: {_clip(text, 300)}", ""]
        if project:
            md += [f"**Project:** {project}" + (f" - primer: `{primer}`" if primer else "")]
        if draft:
            md += [f"**Local draft (start from this, fix what is wrong):** `{draft}`"]
        if paths:
            md += ["", "**Notes that matter (read only what you need):**"] + [f"- `{p}`" for p in paths]
        md += ["", "**Machines right now:**"] + [f"- {x}" for x in self.compute()]
        md += ["", "**Rules:**"] + [f"- {r}" for r in rules]
        md += ["", "**Go as far as you can:** build it, run it, test it, fix it. Put results"
               + (f" in `{results}`" if results else " next to the notes") + " and say what you changed.",
               "**Report back:** 1-3 short sentences that can be read aloud on the handheld."]
        body = "\n".join(md).strip() + "\n"
        path = None
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            title = re.sub(r"[^\w .-]+", "", (clean.split("\n")[0][5:] if clean else text))[:50].strip() or "order"
            path = self.dir / f"{stamp} {title}.md"
            path.write_text("---\ntype: work-order\nstatus: open\n" + f"project: {project or ''}\nfrom: {client}\n---\n\n"
                            + body, encoding="utf-8")
        except OSError:
            path = None
        return {"text": body + (f"\n(Order note: `{path}`)" if path else ""), "path": str(path) if path else "",
                "project": project}
