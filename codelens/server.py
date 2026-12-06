"""
CodeLens server (Python standard library only).

  GET  /                          web UI
  GET  /api/status                LLM provider, GitHub config, counters
  GET  /api/samples               bundled example diffs
  POST /api/review                {"diff": "...", "repoPath": "...", "useLLM": true}
  POST /api/review/pr             {"url": "https://github.com/owner/repo/pull/123"}
  GET  /api/reviews               review history
  GET  /api/reviews/<id>          one review
  POST /webhook/github            GitHub pull_request webhook (signature verified)
"""
from __future__ import annotations

import json
import mimetypes
import os
import sys
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import github, llm
from .reviewer import Reviewer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
STATIC = os.path.join(ROOT, "static")
SAMPLES = os.path.join(ROOT, "samples")
DEMO_REPO = os.path.join(SAMPLES, "demo-repo")


def load_samples() -> list[dict]:
    out = []
    for fn in sorted(os.listdir(SAMPLES)):
        if fn.endswith(".diff"):
            with open(os.path.join(SAMPLES, fn), encoding="utf-8") as f:
                out.append({"id": fn[:-5], "name": fn[3:-5].replace("-", " ").title(), "diff": f.read()})
    return out


def make_handler(reviewer: Reviewer):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CodeLens/1.0"

        def log_message(self, fmt, *args):
            if os.environ.get("LOG"):
                super().log_message(fmt, *args)

        def _json(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self, limit=2_000_000) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError("payload too large")
            return self.rfile.read(n)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/api/status":
                return self._json(200, {"llm": llm.provider_name(), "github": bool(os.environ.get("GITHUB_TOKEN")),
                                        "webhookSecret": bool(os.environ.get("GITHUB_WEBHOOK_SECRET")),
                                        "demoRepo": DEMO_REPO, "stats": reviewer.stats})
            if path == "/api/samples":
                return self._json(200, load_samples())
            if path == "/api/reviews":
                return self._json(200, reviewer.history())
            if path.startswith("/api/reviews/"):
                r = reviewer.get(path.rsplit("/", 1)[-1])
                return self._json(200 if r else 404, r or {"error": "not found"})
            return self._static(path)

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                raw = self._body()
            except ValueError as e:
                return self._json(413, {"error": str(e)})
            if path == "/webhook/github":
                if not github.verify_signature(os.environ.get("GITHUB_WEBHOOK_SECRET", ""), raw, self.headers.get("X-Hub-Signature-256")):
                    return self._json(401, {"error": "bad signature"})
                try:
                    return self._json(200, github.handle_webhook(reviewer, self.headers.get("X-GitHub-Event", ""), json.loads(raw)))
                except Exception as e:
                    return self._json(500, {"error": f"{type(e).__name__}: {e}"})
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return self._json(400, {"error": "invalid JSON"})
            client = self.client_address[0]
            if path == "/api/review":
                diff = str(body.get("diff", ""))
                if not diff.strip():
                    return self._json(400, {"error": "Paste a unified diff (git diff output) first."})
                repo = body.get("repoPath") or None
                if repo == "demo":
                    repo = DEMO_REPO
                res = reviewer.review(diff, repo_path=repo, use_llm=bool(body.get("useLLM", True)), client=client,
                                      title=str(body.get("title", ""))[:120])
                return self._json(res.pop("status", 200) if "error" in res else 200, res)
            if path == "/api/review/pr":
                parsed = github.parse_pr_url(str(body.get("url", "")))
                if not parsed:
                    return self._json(400, {"error": "Expected a URL like https://github.com/owner/repo/pull/123"})
                try:
                    diff = github.fetch_pr_diff(*parsed)
                except urllib.error.HTTPError as e:
                    return self._json(502, {"error": f"GitHub returned {e.code}. Private repo? Set GITHUB_TOKEN."})
                except Exception as e:
                    return self._json(502, {"error": f"Could not reach GitHub: {e}"})
                owner, repo, num = parsed
                res = reviewer.review(diff, use_llm=bool(body.get("useLLM", True)), client=client, title=f"{owner}/{repo}#{num}")
                return self._json(res.pop("status", 200) if "error" in res else 200, res)
            return self._json(404, {"error": "not found"})

        def _static(self, path):
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            full = os.path.abspath(os.path.join(STATIC, rel))
            if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
                return self._json(404, {"error": "not found"})
            with open(full, "rb") as f:
                data = f.read()
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or "javascript" in ctype:
                ctype += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main():
    port = int(os.environ.get("PORT", sys.argv[1] if len(sys.argv) > 1 else 8080))
    reviewer = Reviewer(os.path.join(ROOT, "data"))
    provider = llm.provider_name()
    print(f"CodeLens running at http://localhost:{port}")
    print(f"  LLM: {provider or 'off (rules-only). Set OPENAI_API_KEY / AZURE_OPENAI_* / ANTHROPIC_API_KEY to enable'}")
    print(f"  GitHub: {'token set' if os.environ.get('GITHUB_TOKEN') else 'no token (public PRs only)'}")
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(reviewer)).serve_forever()


if __name__ == "__main__":
    main()
