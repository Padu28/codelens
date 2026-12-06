"""
Review pipeline:

    diff ──parse──► files ──rules──► findings ─┐
                     │                         ├─► merge + dedupe ─► risk score + verdict ─► cache/history
                     └─► repo context (BM25) ─► LLM (optional) ─┘

Production concerns handled here:
  * Cache: identical diffs (same sha256) are never reviewed twice (saves LLM cost on re-pushes).
  * Rate limiting: token bucket per client/repo, so one noisy repo can't burn the LLM budget.
  * Graceful degradation: if the LLM times out or errors, the rule-based review is still returned.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict

from . import llm
from .analyzers import SEVERITY_ORDER, Finding, analyze
from .context import Index
from .diff import parse_diff, to_json

WEIGHTS = {"critical": 35, "major": 12, "minor": 3, "info": 1}


class TokenBucket:
    def __init__(self, capacity: float, per_second: float):
        self.capacity, self.rate = capacity, per_second
        self.buckets: dict[str, tuple[float, float]] = {}
        self.lock = threading.Lock()

    def take(self, key: str) -> tuple[bool, float]:
        with self.lock:
            now = time.monotonic()
            tokens, last = self.buckets.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens < 1:
                self.buckets[key] = (tokens, now)
                return False, (1 - tokens) / self.rate
            self.buckets[key] = (tokens - 1, now)
            return True, 0.0


class Reviewer:
    def __init__(self, data_dir: str, cache_size: int = 200):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.history_file = os.path.join(data_dir, "reviews.json")
        self.cache: OrderedDict[str, dict] = OrderedDict()
        self.cache_size = cache_size
        self.indexes: dict[str, tuple[float, Index]] = {}
        self.limiter = TokenBucket(capacity=10, per_second=10 / 60)  # 10 reviews/minute per client, bursts of 10
        self.stats = {"reviews": 0, "cacheHits": 0, "llmCalls": 0, "llmErrors": 0, "rateLimited": 0}
        self.lock = threading.Lock()
        try:
            with open(self.history_file, encoding="utf-8") as f:
                for r in json.load(f)[-cache_size:]:
                    self.cache[r["id"]] = r
        except (OSError, ValueError):
            pass

    # ---------- context ----------
    def index_for(self, repo_path: str | None) -> Index | None:
        if not repo_path or not os.path.isdir(repo_path):
            return None
        key = os.path.abspath(repo_path)
        cached = self.indexes.get(key)
        if cached and time.time() - cached[0] < 300:
            return cached[1]
        idx = Index.from_directory(key)
        self.indexes[key] = (time.time(), idx)
        return idx

    # ---------- main entry ----------
    def review(self, diff_text: str, *, repo_path: str | None = None, use_llm: bool = True,
               client: str = "anonymous", title: str = "") -> dict:
        diff_id = hashlib.sha256((diff_text + "|" + str(use_llm and llm.provider_name())).encode()).hexdigest()[:16]
        with self.lock:
            if diff_id in self.cache:
                self.cache.move_to_end(diff_id)
                self.stats["cacheHits"] += 1
                return {**self.cache[diff_id], "cached": True}
        ok, retry = self.limiter.take(client)
        if not ok:
            self.stats["rateLimited"] += 1
            return {"error": f"Rate limit exceeded – try again in {retry:.0f}s", "retryAfter": round(retry, 1), "status": 429}

        t0 = time.perf_counter()
        files = parse_diff(diff_text)
        if not files:
            return {"error": "Could not find any file changes in this diff.", "status": 400}
        findings = [f.to_dict() for f in analyze(files)]

        # related code for each changed file (top hunks' identifiers as the query)
        index = self.index_for(repo_path)
        context: list[dict] = []
        if index:
            seen = set()
            for f in files:
                query = " ".join(ln.text for h in f.hunks for ln in h.lines if ln.kind != "del")[:4000]
                for hit in index.search(query, k=3, exclude_path=f.path):
                    key = (hit["path"], hit["start"])
                    if key not in seen:
                        seen.add(key)
                        context.append({**hit, "forFile": f.path})

        summary, provider, llm_ms, llm_error = "", None, 0, None
        if use_llm and llm.provider_name():
            provider = llm.provider_name()
            added = {f.path: {ln.new_no for ln in f.added()} for f in files}
            t1 = time.perf_counter()
            try:
                self.stats["llmCalls"] += 1
                text = llm.complete(llm.build_prompt(diff_text[:20000], context[:6], findings))
                summary, extra = llm.parse_response(text, added)
                existing = {(x["path"], x["line"], x["category"]) for x in findings}
                findings += [x for x in extra if (x["path"], x["line"], x["category"]) not in existing]
            except Exception as e:  # degrade gracefully: rules-only review
                self.stats["llmErrors"] += 1
                llm_error = f"{type(e).__name__}: {e}"[:200]
            llm_ms = round((time.perf_counter() - t1) * 1000)

        findings.sort(key=lambda x: (SEVERITY_ORDER[x["severity"]], x["path"], x["line"]))
        counts = {s: sum(1 for x in findings if x["severity"] == s) for s in WEIGHTS}
        by_cat: dict[str, int] = {}
        for x in findings:
            by_cat[x["category"]] = by_cat.get(x["category"], 0) + 1
        additions = sum(f.stats()[0] for f in files)
        deletions = sum(f.stats()[1] for f in files)
        size_risk = min(15, additions // 40)  # big PRs are riskier and harder to review
        risk = min(100, sum(WEIGHTS[x["severity"]] * x.get("confidence", 1) for x in findings) + size_risk)
        verdict = "request_changes" if counts["critical"] or counts["major"] else "comment" if counts["minor"] else "approve"

        result = {
            "id": diff_id, "title": title or self._title(files), "createdAt": int(time.time() * 1000),
            "verdict": verdict, "risk": round(risk), "counts": counts, "byCategory": by_cat,
            "summary": summary or self._summary(files, findings, verdict),
            "findings": findings, "files": to_json(files), "context": context,
            "stats": {"files": len(files), "additions": additions, "deletions": deletions},
            "engine": {"rules": True, "llm": provider, "llmMs": llm_ms, "llmError": llm_error,
                       "contextChunks": len(index.chunks) if index else 0,
                       "totalMs": round((time.perf_counter() - t0) * 1000)},
            "cached": False,
        }
        with self.lock:
            self.stats["reviews"] += 1
            self.cache[diff_id] = result
            while len(self.cache) > self.cache_size:
                self.cache.popitem(last=False)
            self._persist()
        return result

    def history(self) -> list[dict]:
        return [{k: r[k] for k in ("id", "title", "createdAt", "verdict", "risk", "counts", "stats")}
                for r in reversed(self.cache.values())]

    def get(self, rid: str) -> dict | None:
        return self.cache.get(rid)

    # ---------- helpers ----------
    @staticmethod
    def _title(files) -> str:
        names = [f.path.split("/")[-1] for f in files[:3]]
        more = f" +{len(files) - 3} more" if len(files) > 3 else ""
        return f"Changes to {', '.join(names)}{more}"

    @staticmethod
    def _summary(files, findings, verdict) -> str:
        if not findings:
            return f"Reviewed {len(files)} file(s). No issues found by the automated checks – looks good to merge."
        top = [x for x in findings if x["severity"] in ("critical", "major")]
        sec = sum(1 for x in findings if x["category"] == "security")
        parts = [f"Reviewed {len(files)} file(s) and found {len(findings)} issue(s)"]
        if sec:
            parts.append(f"including {sec} security issue(s)")
        s = " ".join(parts) + "."
        if top:
            s += f" Most important: {top[0]['message'].rstrip('.')} ({top[0]['path']}:{top[0]['line']})."
        if verdict == "request_changes":
            s += " Please address the critical/major items before merging."
        return s

    def _persist(self) -> None:
        tmp = self.history_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(list(self.cache.values()), f)
        os.replace(tmp, self.history_file)

    def markdown(self, result: dict) -> str:
        """Review body posted to GitHub."""
        icon = {"request_changes": "🔴 Changes requested", "comment": "🟡 Comments", "approve": "🟢 Looks good"}[result["verdict"]]
        c = result["counts"]
        lines = [f"## CodeLens review – {icon}", "", result["summary"], "",
                 f"**Risk score:** {result['risk']}/100 · critical {c['critical']} · major {c['major']} · minor {c['minor']} · info {c['info']}"]
        return "\n".join(lines)


def finding_comment(f: dict) -> str:
    sev = {"critical": "🛑 **Critical**", "major": "⚠️ **Major**", "minor": "💡 Minor", "info": "ℹ️ Info"}[f["severity"]]
    body = f"{sev} · _{f['category']}_ — {f['message']}"
    if f.get("suggestion"):
        body += f"\n\n**Suggestion:** {f['suggestion']}"
    return body
