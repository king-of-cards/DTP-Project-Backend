"""Runs an approach on every evaluation card and scores it.

    python tests/eval/run_eval.py baseline --model gemini-3.5-flash-lite
    python tests/eval/run_eval.py a --model gemini-3.5-flash-lite
    python tests/eval/run_eval.py c --on a --model gemini-3.5-flash-lite   (self-check on a's saved answers)
    python tests/eval/run_eval.py report                                     (table of every saved run)
    options: --cards kn_wedding_1,hi_wedding   only these cards

Per card and in total: planted mistakes found (recall), false alarms (issues matching no planted
mistake), lines read exactly, seconds and AI requests. Raw answers are saved in
tests/eval/results/<approach>__<model>.json. No database is used (and it could only be SQLite).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import unicodedata
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
os.environ["DATABASE_URL"] = "sqlite://"  # never RDS: the eval needs no database at all
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import logging  # noqa: E402

logging.getLogger("uvicorn.error").setLevel(logging.ERROR)

from app.services import checker  # noqa: E402
from approaches import APPROACHES, AIFailed, c_verify  # noqa: E402

CARDS = HERE / "cards"
RESULTS = HERE / "results"


def norm(s: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(s or "")).split())


def score(truth: dict, lines: list[str], issues: list[dict]) -> dict:
    """Matches issues to planted mistakes. An issue finds mistake m when
      exact: its text contains the wrong piece (or one of m's "also" strings), or is a piece
             (2+ chars) of the wrong word that isn't in the correct word (e.g. "ಮಹೊ" for ಮಹೊತ್ಸವಕ್ಕೆ);
      near:  it misread the wrong word but proposes m's correct form (e.g. "ಆದರದರಿಂದ -> ಆದರದಿಂದ"
             for the printed ಆದರದದಿಂದ): the operator sees the right fix in the right place.
    Every other issue is a false alarm (a second issue on an already found mistake is a duplicate)."""
    found: dict[str, str] = {}
    false_alarms, duplicates = [], 0
    for issue in issues:
        text, fix = norm(issue.get("original")), norm(issue.get("suggestion"))
        hit = None
        for m in truth["mistakes"]:
            wrong, correct = norm(m["wrong"]), norm(m["correct"])
            if any(norm(x) in text for x in [wrong, *m["also"]] if x) or \
                    (len(text) >= 2 and text in wrong and text not in correct):
                hit = (m["id"], "exact")
                break
        if hit is None:
            for m in truth["mistakes"]:
                correct = norm(m["correct"])
                if correct and correct in fix and correct not in text:
                    hit = (m["id"], "near")
                    break
        if hit is None:
            false_alarms.append(f"{issue.get('original')!s} -> {issue.get('suggestion')!s} ({issue.get('explanation')!s})")
        elif hit[0] in found:
            duplicates += 1
        else:
            found[hit[0]] = hit[1]
    read = {norm(x) for x in lines}
    exact = sum(1 for t in truth["lines"] if norm(t) in read)
    return {"planted": len(truth["mistakes"]), "found": len(found),
            "near": sum(1 for v in found.values() if v == "near"),
            "missed": [f"{m['kind']}: {m['wrong']}" for m in truth["mistakes"] if m["id"] not in found],
            "false_alarms": false_alarms, "duplicates": duplicates,
            "lines_exact": exact, "lines_total": len(truth["lines"]),
            "misread": [t for t in truth["lines"] if norm(t) not in read]}


def rescore(row: dict, truth: dict) -> dict:
    """Scores a saved answer again (no AI request), so the scorer can change freely."""
    result = checker.build_result(row["answer"], truth["languages"])
    return score(truth, result.lines, result.issues)


def run(approach: str, model: str, cards: list[str] | None, on: str | None, tag: str = "") -> Path:
    RESULTS.mkdir(exist_ok=True)
    name = (f"{approach}_on_{on}" if approach == "c" else approach) + (f"-{tag}" if tag else "")
    out = RESULTS / f"{name}__{model}.json"
    saved = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    base = json.loads((RESULTS / f"{on}__{model}.json").read_text(encoding="utf-8")) if approach == "c" else None

    for path in sorted(CARDS.glob("*.json")):
        truth = json.loads(path.read_text(encoding="utf-8"))
        if cards and truth["name"] not in cards:
            continue
        pages = checker.prepare_pages((CARDS / f"{truth['name']}.png").read_bytes(), "image/png")
        for attempt in (1, 2):  # 429 = usually the per-minute limit, 503 = overloaded: wait, try once more
            row = run_card(approach, model, truth, pages, base, on)
            if not any(code in row.get("error", "") for code in ("HTTP 429", "HTTP 503")) or attempt == 2:
                break
            print("  429/503 (rate limit or overloaded): waiting 65 s", flush=True)
            time.sleep(65)
        saved[truth["name"]] = row
        out.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        s = row.get("score")
        print(f"  {truth['name']:24} " + (f"found {s['found']}/{s['planted']}  false {len(s['false_alarms'])}  "
                                          f"lines {s['lines_exact']}/{s['lines_total']}  {row['seconds']}s"
                                          if s else f"FAILED: {row['error'][:300]}"), flush=True)
        if "HTTP 429" in row.get("error", ""):
            print("  quota reached: stopping")
            break
    return out


def run_card(approach: str, model: str, truth: dict, pages, base, on) -> dict:
        started = time.monotonic()
        row: dict = {"card": truth["name"]}
        try:
            if approach == "c":
                b = base.get(truth["name"])
                if not b or not b.get("answer"):
                    raise AIFailed(f"no saved answer of {on} for this card")
                answer, calls = c_verify(pages, truth["languages"], model, b["answer"])
                calls = b["calls"] + calls  # the base approach's requests count too
            else:
                answer, calls = APPROACHES[approach](pages, truth["languages"], model)
            result = checker.build_result(answer, truth["languages"], page_count=len(pages))
            row.update(answer=answer, calls=calls,
                       issues=[{k: i.get(k) for k in ("category", "original", "suggestion", "explanation", "unplaced")}
                               for i in result.issues],
                       score=score(truth, result.lines, result.issues))
        except (AIFailed, checker.CheckError) as e:
            row.update(error=str(getattr(e, "message", e)), calls=locals().get("calls", []))
        row["seconds"] = round(time.monotonic() - started, 1)
        if approach == "c" and "calls" in row and base.get(truth["name"]):
            row["seconds"] += base[truth["name"]].get("seconds", 0)
        return row


def report(paths: list[Path], detail: bool) -> None:
    print(f"\n{'approach':26} {'model':22} {'recall':>13} {'near':>5} {'false alarms':>13} {'(on clean)':>10} "
          f"{'lines exact':>12} {'s/card':>7} {'req/card':>8} {'failed':>6}")
    for path in paths:
        rows = list(json.loads(path.read_text(encoding="utf-8")).values())
        for r in rows:
            if r.get("answer"):
                r["score"] = rescore(r, json.loads((CARDS / f"{r['card']}.json").read_text(encoding="utf-8")))
        ok = [r for r in rows if "score" in r]
        if not ok:
            continue
        planted = sum(r["score"]["planted"] for r in ok)
        found = sum(r["score"]["found"] for r in ok)
        near = sum(r["score"]["near"] for r in ok)
        fa = sum(len(r["score"]["false_alarms"]) for r in ok)
        fa_clean = sum(len(r["score"]["false_alarms"]) for r in ok if r["score"]["planted"] == 0)
        lines = sum(r["score"]["lines_exact"] for r in ok), sum(r["score"]["lines_total"] for r in ok)
        secs = sum(r["seconds"] for r in ok) / len(ok)
        reqs = sum(len(r["calls"]) for r in ok) / len(ok)
        approach, model = path.stem.split("__")
        print(f"{approach:26} {model:22} {found:>3}/{planted:<3} {100 * found / planted:4.0f}% {near:>5} {fa:>13} {fa_clean:>10} "
              f"{lines[0]:>5}/{lines[1]:<3} {100 * lines[0] / lines[1]:3.0f}% {secs:7.1f} {reqs:8.1f} {len(rows) - len(ok):>6}")
        if detail:
            for r in ok:
                s = r["score"]
                print(f"    {r['card']:24} {s['found']}/{s['planted']}  missed: {'; '.join(s['missed']) or '-'}")
                for f in s["false_alarms"]:
                    print(f"        false alarm: {f}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("approach", choices=[*APPROACHES, "c", "report"])
    p.add_argument("--model", default="gemini-3.5-flash-lite")
    p.add_argument("--cards", default="")
    p.add_argument("--on", default="a", help="for c: the approach whose saved answers to verify")
    p.add_argument("--detail", action="store_true")
    p.add_argument("--tag", default="", help="a second run of the same approach: saved as <approach>-<tag>")
    args = p.parse_args()
    if args.approach == "report":
        report(sorted(RESULTS.glob("*.json"), key=lambda x: x.stat().st_mtime), args.detail)
        return
    out = run(args.approach, args.model, [c for c in args.cards.split(",") if c] or None, args.on, args.tag)
    report([out], args.detail)


if __name__ == "__main__":
    main()
