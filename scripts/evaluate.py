"""
Measure review quality against hand-labelled sample PRs (samples/labels.json).

  precision = flagged lines that a human also flagged / all flagged lines   (noise)
  recall    = human-flagged lines we caught / all human-flagged lines      (coverage)

Run with an LLM key set to compare rules-only vs rules+LLM:
    python scripts/evaluate.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
from codelens import llm  # noqa: E402
from codelens.reviewer import Reviewer  # noqa: E402


def evaluate(use_llm: bool):
    with open(os.path.join(ROOT, "samples", "labels.json"), encoding="utf-8") as fh:
        labels = json.load(fh)
    reviewer = Reviewer(tempfile.mkdtemp())
    tp = fp = fn = 0
    rows = []
    for name, truth in labels.items():
        if name.startswith("_"):
            continue
        with open(os.path.join(ROOT, "samples", f"{name}.diff"), encoding="utf-8") as fh:
            diff = fh.read()
        res = reviewer.review(diff, repo_path=os.path.join(ROOT, "samples", "demo-repo"), use_llm=use_llm, client=name)
        flagged = {(f["path"], f["line"]) for f in res["findings"] if f["severity"] != "info" or f["rule"] == "todo"}
        expected = {(t["path"], t["line"]) for t in truth}
        s_tp, s_fp, s_fn = len(flagged & expected), len(flagged - expected), len(expected - flagged)
        tp, fp, fn = tp + s_tp, fp + s_fp, fn + s_fn
        missed = [t["kind"] for t in truth if (t["path"], t["line"]) not in flagged]
        rows.append((name, s_tp, s_fp, s_fn, missed))
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * p * r / (p + r) if p + r else 0
    return rows, p, r, f1


if __name__ == "__main__":
    modes = [False] + ([True] if llm.provider_name() else [])
    for use_llm in modes:
        rows, p, r, f1 = evaluate(use_llm)
        print(f"\n=== {'rules + ' + llm.provider_name() if use_llm else 'rules only'} ===")
        for name, tp, fp, fn, missed in rows:
            print(f"  {name:20s} TP={tp:2d} FP={fp:2d} FN={fn:2d}  {'missed: ' + ', '.join(missed) if missed else ''}")
        print(f"  precision={p:.2f}  recall={r:.2f}  F1={f1:.2f}")
    if len(modes) == 1:
        print("\n(Set OPENAI_API_KEY / AZURE_OPENAI_* / ANTHROPIC_API_KEY to also evaluate the LLM pass.)")
