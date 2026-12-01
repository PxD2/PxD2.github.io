# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk truth bench: how often is a local model *confidently wrong*, and what does pooling fix?

    python -m squawk.truthbench --config ~/.squawk.json --out truth
    python -m squawk.truthbench --modes single vote auto --limit 10      # quick look

Asks the same public fact questions (135 built in, or your own with --questions) in four modes, on whatever Lemonade machines the config (or the
Lemonade Stand) lists:

  single  one answer, one try                      (what most local assistants do)
  vote    three tries spread over the pooled GPUs; any disagreement is said out loud ("I'm not sure")
  auto    vote, and when the tries disagree Squawk looks it up in the sandboxed reader and answers from the source
  verify  vote, then check every answer against a source (slowest, the most right)

Every answer is scored as one of: right, right-but-flagged, wrong-but-flagged, abstained ("couldn't confirm"),
or WRONG AND SURE. The last one is the number that matters for a voice assistant people trust, so it leads the
report, with PASS when the best mode reaches --target (96%) with zero wrong-and-sure. Writes <out>.md (a table
ready to publish), <out>.json (every answer, for anyone to re-score) and <out>-train.jsonl (every answer a source
confirmed, as chat pairs a local model can later be fine-tuned on).
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import statistics
import time
import unicodedata
from pathlib import Path

from .lemonade import LemonadeError

# Stable public facts with every accepted spelling. Mix of easy, regional and "small models slip here".
QUESTIONS: list[tuple[str, list[str]]] = [
    ("What is the tallest mountain in Arizona?", ["humphreys"]),
    ("What is the capital of Australia?", ["canberra"]),
    ("What is the capital of Canada?", ["ottawa"]),
    ("What is the largest moon of Saturn?", ["titan"]),
    ("Which chemical element has atomic number 79?", ["gold"]),
    ("Who wrote the novel The Old Man and the Sea?", ["hemingway"]),
    ("In what year did Apollo 11 land on the Moon?", ["1969"]),
    ("What is the capital of New Zealand?", ["wellington"]),
    ("What is the smallest planet in our solar system?", ["mercury"]),
    ("Who painted The Persistence of Memory?", ["dali"]),
    ("What is the highest uninterrupted waterfall in the world?", ["angel falls", "kerepakupai"]),
    ("What is the currency of Switzerland?", ["franc"]),
    ("What is the capital of Turkey?", ["ankara"]),
    ("What is the deepest lake in the world?", ["baikal"]),
    ("What is the tallest mountain in Africa?", ["kilimanjaro"]),
    ("What is the capital of Brazil?", ["brasilia"]),
    ("Which planet has the Great Red Spot?", ["jupiter"]),
    ("Who developed the general theory of relativity?", ["einstein"]),
    ("Which US state is the largest by area?", ["alaska"]),
    ("What is the capital of Arizona?", ["phoenix"]),
    ("What is the highest point in Texas?", ["guadalupe peak"]),
    ("What is the highest mountain in Colorado?", ["elbert"]),
    ("What is the longest river in Africa?", ["nile"]),
    ("What is the capital of Morocco?", ["rabat"]),
    ("What is the largest ocean on Earth?", ["pacific"]),
    ("In what year did the Berlin Wall fall?", ["1989"]),
    ("Who wrote Pride and Prejudice?", ["austen"]),
    ("What is the county seat of Apache County, Arizona?", ["st johns", "saint johns", "st. johns"]),
    ("What is the capital of Myanmar?", ["naypyidaw", "nay pyi taw", "naypyitaw"]),
    ("What is the largest lake in Africa?", ["victoria"]),
    ("What is the hardest naturally occurring mineral?", ["diamond"]),
    ("How many bones are in the adult human body?", ["206"]),
    ("Who was the first person to travel into space?", ["gagarin"]),
    ("Which river carved the Grand Canyon?", ["colorado"]),
    ("What is the capital of Kazakhstan?", ["astana"]),
    ("What is the tallest building in the world?", ["burj khalifa"]),
    ("Which noble gas has atomic number 10?", ["neon"]),
    ("What is the highest mountain in North America?", ["denali", "mckinley"]),
    ("What is the largest planet in our solar system?", ["jupiter"]),
    ("What is the capital of Nigeria?", ["abuja"]),
    # ---- set 2: geography ----
    ("What is the capital of Japan?", ["tokyo"]),
    ("What is the capital of Egypt?", ["cairo"]),
    ("What is the capital of Peru?", ["lima"]),
    ("What is the capital of Kenya?", ["nairobi"]),
    ("What is the capital of Norway?", ["oslo"]),
    ("What is the capital of Vietnam?", ["hanoi"]),
    ("What is the capital of Pakistan?", ["islamabad"]),
    ("What is the capital of South Korea?", ["seoul"]),
    ("What is the capital of Argentina?", ["buenos aires"]),
    ("What is the capital of Switzerland?", ["bern", "berne"]),
    ("What is the capital of New Mexico?", ["santa fe"]),
    ("What is the capital of Nevada?", ["carson city"]),
    ("What is the capital of Utah?", ["salt lake city"]),
    ("What is the capital of Colorado?", ["denver"]),
    ("What is the capital of California?", ["sacramento"]),
    ("What is the capital of Texas?", ["austin"]),
    ("What is the largest desert in the world, including polar deserts?", ["antarctic", "antarctica"]),
    ("What is the largest hot desert in the world?", ["sahara"]),
    ("What is the highest mountain in the world above sea level?", ["everest"]),
    ("What is the second highest mountain in the world?", ["k2"]),
    ("What is the longest river in the United States?", ["missouri"]),
    ("Which country has the largest land area?", ["russia"]),
    ("What is the smallest country in the world by area?", ["vatican"]),
    ("What is the largest island in the world?", ["greenland"]),
    ("Which sea is the lowest point on land on Earth?", ["dead sea"]),
    ("What is the largest lake in North America by area?", ["superior"]),
    ("What strait separates Europe and Africa at the Mediterranean entrance?", ["gibraltar"]),
    ("In which US state is the Petrified Forest National Park?", ["arizona"]),
    ("In which US state is Mount Rushmore?", ["south dakota"]),
    ("Which dam on the Colorado River forms Lake Mead?", ["hoover"]),
    ("Which dam forms Lake Powell?", ["glen canyon"]),
    ("What is the largest city in Arizona?", ["phoenix"]),
    ("Which Arizona city is home to Northern Arizona University?", ["flagstaff"]),
    ("Which mountain range runs along the border of Spain and France?", ["pyrenees"]),
    ("What is the longest mountain range on land?", ["andes"]),
    # ---- set 2: science ----
    ("What is the chemical symbol for sodium?", ["na"]),
    ("What gas do plants take in for photosynthesis?", ["carbon dioxide", "co2"]),
    ("What is the most abundant gas in Earth's atmosphere?", ["nitrogen"]),
    ("What is the boiling point of water at sea level in degrees Celsius?", ["100"]),
    ("Which planet is known as the Red Planet?", ["mars"]),
    ("Which planet is farthest from the Sun?", ["neptune"]),
    ("What is the closest star to Earth after the Sun?", ["proxima centauri"]),
    ("What particle in an atom has a negative charge?", ["electron"]),
    ("What is the powerhouse of the cell?", ["mitochondria", "mitochondrion"]),
    ("What is the largest organ of the human body?", ["skin"]),
    ("How many chromosomes do humans normally have?", ["46"]),
    ("What is the SI unit of electrical resistance?", ["ohm"]),
    ("What is the SI unit of power?", ["watt"]),
    ("Which element has the chemical symbol Fe?", ["iron"]),
    ("Which element has atomic number 6?", ["carbon"]),
    ("What is the freezing point of water in degrees Fahrenheit?", ["32"]),
    ("Who proposed the three laws of motion?", ["newton"]),
    ("Who discovered penicillin?", ["fleming"]),
    ("Which blood type is known as the universal donor?", ["o negative", "o-negative", "o neg"]),
    ("What is the hardest tissue in the human body?", ["enamel"]),
    # ---- set 2: history and people ----
    ("Who was the first president of the United States?", ["washington"]),
    ("In what year did the United States declare independence?", ["1776"]),
    ("In what year did World War II end?", ["1945"]),
    ("In what year did World War I begin?", ["1914"]),
    ("Who wrote the Declaration of Independence's first draft?", ["jefferson"]),
    ("In what year did Arizona become a US state?", ["1912"]),
    ("Which state was the 48th to join the United States?", ["arizona"]),
    ("Who was the first person to walk on the Moon?", ["armstrong"]),
    ("In what year did the Titanic sink?", ["1912"]),
    ("Who invented the telephone, credited with the first US patent?", ["bell"]),
    ("Who wrote Hamlet?", ["shakespeare"]),
    ("Who wrote Nineteen Eighty-Four?", ["orwell"]),
    ("Who painted the Mona Lisa?", ["leonardo", "da vinci"]),
    ("Who composed the Ninth Symphony that includes Ode to Joy?", ["beethoven"]),
    ("Which ship carried the Pilgrims to America in 1620?", ["mayflower"]),
    ("What was the name of the first artificial satellite?", ["sputnik"]),
    ("Who was the British prime minister for most of World War II?", ["churchill"]),
    ("Which empire built Machu Picchu?", ["inca"]),
    ("In what year was the Battle of Gettysburg fought?", ["1863"]),
    ("Who was president of the United States during the Civil War?", ["lincoln"]),
    # ---- set 2: tech and everyday ----
    ("Which company makes the Ryzen line of processors?", ["amd", "advanced micro devices"]),
    ("Which company makes the Radeon graphics cards?", ["amd", "advanced micro devices"]),
    ("What does CPU stand for?", ["central processing unit"]),
    ("What does GPU stand for?", ["graphics processing unit"]),
    ("Who created the Linux kernel?", ["torvalds"]),
    ("Who created the Python programming language?", ["van rossum", "guido"]),
    ("How many bits are in a byte?", ["8", "eight"]),
    ("What is the binary number 1010 in decimal?", ["10", "ten"]),
    ("How many sides does a hexagon have?", ["6", "six"]),
    ("What is the square root of 144?", ["12", "twelve"]),
    ("How many minutes are in a day?", ["1440", "1 440", "1,440"]),
    ("How many states are in the United States?", ["50", "fifty"]),
    ("How many continents are there by the most common count?", ["7", "seven"]),
    ("What is the largest mammal?", ["blue whale"]),
    ("What is the fastest land animal?", ["cheetah"]),
    ("What is the state bird of Arizona?", ["cactus wren"]),
    ("What is the state tree of Arizona?", ["palo verde"]),
    ("What is the national animal of Scotland?", ["unicorn"]),
    ("What is the main language spoken in Brazil?", ["portuguese"]),
    ("What currency does Japan use?", ["yen"]),
]

MODES = {
    "single": {"votes": 1, "lookup": "off", "label": "One model, one try"},
    "vote": {"votes": 3, "lookup": "ask", "label": "Stand vote (3 tries across the pool)"},
    "auto": {"votes": 3, "lookup": "auto", "label": "Stand vote + look it up on doubt"},
    "verify": {"votes": 3, "lookup": "verify", "label": "Stand vote + check every answer against a source"},
}

ABSTAIN = re.compile(r"couldn.?t confirm|didn.?t find a source|couldn.?t reach a source|couldn.?t read them", re.I)
FLAGGED = re.compile(r"^i.?m not completely sure", re.I)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = s.replace("saint ", "st ").replace("st. ", "st ")
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def score(answer: str, accept: list[str]) -> str:
    """right | flagged_right | flagged_wrong | abstained | sure_wrong"""
    a = norm(answer)
    right = any(f" {' '.join(norm(x).split())} " in f" {' '.join(a.split())} " for x in accept)
    flagged = bool(FLAGGED.search(answer.strip()))
    if right:
        return "flagged_right" if flagged else "right"
    if ABSTAIN.search(answer):
        return "abstained"
    return "flagged_wrong" if flagged else "sure_wrong"


def run_mode(hub, mode: str, questions, tier: str = "medium", log=print) -> list[dict]:
    cfg = MODES[mode]
    hub.config["votes"] = cfg["votes"]
    hub.lookup_mode = cfg["lookup"]
    rows = []
    for i, (q, accept) in enumerate(questions):
        t0 = time.time()
        try:
            r = hub.ask(q, tier=tier, client=f"truthbench-{mode}-{i}")
            ans, err = r.get("answer", ""), None
        except LemonadeError as e:
            r, ans, err = {}, "", str(e)[:200]
        verdict = score(ans, accept) if not err else "error"
        rows.append({"mode": mode, "q": q, "accept": accept, "answer": ans, "verdict": verdict, "error": err,
                     "seconds": round(time.time() - t0, 3), "nodes": r.get("nodes_used") or [r.get("node")],
                     "model": r.get("model", ""), "votes": r.get("votes", 1), "agreement": r.get("agreement"),
                     "looked_up": bool(r.get("looked_up")), "confirmed": bool(r.get("confirmed")),
                     "sources": [s["title"] for s in r.get("sources", [])]})
        log(f"[{mode}] {i + 1}/{len(questions)} {verdict:13s} {rows[-1]['seconds']:6.1f}s  {q}")
    return rows


def summarize(rows: list[dict]) -> dict:
    n = len(rows) or 1
    c = {k: sum(r["verdict"] == k for r in rows)
         for k in ("right", "flagged_right", "flagged_wrong", "abstained", "sure_wrong", "error")}
    secs = sorted(r["seconds"] for r in rows if r["verdict"] != "error") or [0]
    p95 = secs[min(len(secs) - 1, int(round(0.95 * (len(secs) - 1))))]
    return {**c, "n": len(rows),
            "accuracy": round((c["right"] + c["flagged_right"]) / n, 3),
            "sure_wrong_rate": round(c["sure_wrong"] / n, 3),
            "honest_rate": round(1 - c["sure_wrong"] / n, 3),   # right, or said it wasn't sure
            "p50_s": round(statistics.median(secs), 2), "p95_s": round(p95, 2),
            "looked_up": sum(r["looked_up"] for r in rows),
            "nodes": sorted({x for r in rows for x in r["nodes"] if x})}


def markdown(summary: dict, rows: list[dict], meta: dict) -> str:
    pct = lambda v: f"{100 * v:.0f}%"  # noqa: E731
    out = ["# Squawk truth bench", "",
           f"Run {meta['when']} · {meta['n']} public fact questions per mode · tier `{meta['tier']}` · "
           f"machines: {', '.join(meta['nodes']) or 'none'}", ""] + ([f"**{meta['verdict']}**", ""] if meta.get("verdict") else [])
    out += ["| Mode | Right | **Wrong and sure** | Wrong but flagged | Couldn't confirm | Looked up | p50 s | p95 s |",
            "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for m, s in summary.items():
        out.append(f"| {MODES[m]['label']} | {pct(s['accuracy'])} | **{s['sure_wrong']} ({pct(s['sure_wrong_rate'])})** | "
                   f"{s['flagged_wrong']} | {s['abstained']} | {s['looked_up']} | {s['p50_s']} | {s['p95_s']} |")
    bad = [r for r in rows if r["verdict"] == "sure_wrong"]
    if bad:
        out += ["", "Wrong and sure (every one, so nothing is hidden):", ""]
        out += [f"- `{r['mode']}` {r['q']} → {r['answer'][:160]!r}" for r in bad]
    out += ["", "Method: questions and accepted answers are in `squawk/truthbench.py`. An answer is right if it names an "
            "accepted answer; flagged if Squawk opened with \"I'm not completely sure\"; abstained if it said it couldn't "
            "confirm from its sources. *Wrong and sure* = a wrong answer said with no warning — the failure that "
            "matters most when you are listening, not reading. Times are wall clock from question to final answer "
            "(including any look-up), after the models are warm. Every answer is in the .json file so anyone can re-score it.",
            "", f"Host: {meta['host']}"]
    if meta.get("gpu"):
        out.append(f"GPU on the host: {meta['gpu']}")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="squawk.truthbench", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(Path.home() / ".squawk.json"))
    ap.add_argument("--modes", nargs="*", default=list(MODES), choices=list(MODES))
    ap.add_argument("--tier", default="medium", choices=["small", "medium", "large"])
    ap.add_argument("--limit", type=int, default=0, help="only the first N questions")
    ap.add_argument("--questions", help="your own question set: a JSON list of [question, [accepted answers...]]")
    ap.add_argument("--target", type=float, default=0.96, help="pass mark for accuracy with zero wrong-and-sure (default 0.96)")
    ap.add_argument("--out", default="truth", help="file name without extension")
    a = ap.parse_args(argv)
    from .__main__ import DEFAULT
    from .hub import Hub
    from . import gpu as G
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8")) if Path(a.config).exists() else dict(DEFAULT)
    hub = Hub(cfg)
    hub.fleet.refresh()
    if not any(n.alive for n in hub.fleet.nodes):
        raise SystemExit("No Lemonade server answered. Start Lemonade (and join your machines) first.")
    hub.facts = None   # measure the models and the look-up, not answers remembered from an earlier run
    bank = [tuple(x) for x in json.loads(Path(a.questions).read_text(encoding="utf-8"))] if a.questions else QUESTIONS
    qs = bank[: a.limit] if a.limit else bank
    try:   # warm every model once so the first question isn't timing a model load
        hub.config["votes"], hub.lookup_mode = 3, "off"
        hub.ask("Say ready.", tier=a.tier, client="truthbench-warm")
    except LemonadeError:
        pass
    rows: list[dict] = []
    for m in a.modes:
        rows += run_mode(hub, m, qs, a.tier)
    summary = {m: summarize([r for r in rows if r["mode"] == m]) for m in a.modes}
    g = G.summary(G.read())
    meta = {"when": time.strftime("%Y-%m-%d %H:%M"), "n": len(qs), "tier": a.tier, "host": platform.platform(),
            "nodes": sorted({x for s in summary.values() for x in s["nodes"]}), "gpu": g}
    Path(a.out + ".json").write_text(json.dumps({"meta": meta, "summary": summary, "answers": rows}, indent=2),
                                     encoding="utf-8")
    best = max(summary, key=lambda m: (summary[m]["accuracy"], -summary[m]["sure_wrong"]))
    b = summary[best]
    meta["target"] = a.target
    meta["verdict"] = (f"{'PASS' if b['accuracy'] >= a.target and b['sure_wrong'] == 0 else 'NOT YET'}: best mode "
                       f"'{best}' {100 * b['accuracy']:.1f}% right, {b['sure_wrong']} wrong-and-sure "
                       f"(target {100 * a.target:.0f}% and zero)")
    # Every answer a source confirmed becomes a training pair, so the local models can learn it later.
    with open(a.out + "-train.jsonl", "w", encoding="utf-8") as fh:
        for r in rows:
            if r["confirmed"] and r["verdict"] in ("right", "flagged_right"):
                fh.write(json.dumps({"messages": [{"role": "user", "content": r["q"]},
                                                  {"role": "assistant", "content": r["answer"]}],
                                     "sources": r["sources"]}) + "\n")
    md = markdown(summary, rows, meta)
    Path(a.out + ".md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
