"""
GitHub integration.

Webhook mode (a GitHub App or repo webhook pointing at POST /webhook/github):
  1. verify the X-Hub-Signature-256 HMAC with GITHUB_WEBHOOK_SECRET (reject forgeries)
  2. on pull_request opened / synchronize / reopened -> download the PR diff
  3. review it and post ONE review with inline comments on the exact changed lines

Env: GITHUB_TOKEN (repo scope / app installation token), GITHUB_WEBHOOK_SECRET.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import urllib.request

from .reviewer import Reviewer, finding_comment

API = "https://api.github.com"


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not secret:
        return True  # local development without a secret
    if not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)  # constant-time compare (no timing attacks)


def _request(method: str, url: str, accept: str = "application/vnd.github+json", body: dict | None = None) -> bytes:
    headers = {"Accept": accept, "User-Agent": "codelens-reviewer", "X-GitHub-Api-Version": "2022-11-28"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def parse_pr_url(url: str) -> tuple[str, str, int] | None:
    m = re.match(r"https?://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)", url.strip())
    return (m.group(1), m.group(2), int(m.group(3))) if m else None


def fetch_pr_diff(owner: str, repo: str, number: int) -> str:
    return _request("GET", f"{API}/repos/{owner}/{repo}/pulls/{number}", accept="application/vnd.github.v3.diff").decode("utf-8", "replace")


def post_review(owner: str, repo: str, number: int, commit_id: str, result: dict, reviewer: Reviewer) -> dict:
    comments = [{"path": f["path"], "line": f["line"], "side": "RIGHT", "body": finding_comment(f)}
                for f in result["findings"] if f["severity"] != "info"][:50]  # GitHub caps big reviews
    event = {"request_changes": "REQUEST_CHANGES", "comment": "COMMENT", "approve": "COMMENT"}[result["verdict"]]
    payload = {"commit_id": commit_id, "body": reviewer.markdown(result), "event": event, "comments": comments}
    return json.loads(_request("POST", f"{API}/repos/{owner}/{repo}/pulls/{number}/reviews", body=payload))


def handle_webhook(reviewer: Reviewer, event: str, payload: dict) -> dict:
    if event == "ping":
        return {"ok": True, "pong": True}
    if event != "pull_request" or payload.get("action") not in ("opened", "synchronize", "reopened", "ready_for_review"):
        return {"ok": True, "ignored": f"{event}/{payload.get('action')}"}
    pr = payload["pull_request"]
    owner, repo = payload["repository"]["owner"]["login"], payload["repository"]["name"]
    diff = fetch_pr_diff(owner, repo, pr["number"])
    result = reviewer.review(diff, use_llm=True, client=f"{owner}/{repo}", title=f"{owner}/{repo}#{pr['number']} {pr['title']}")
    if "error" in result:
        return {"ok": False, **result}
    posted = post_review(owner, repo, pr["number"], pr["head"]["sha"], result, reviewer)
    return {"ok": True, "reviewId": result["id"], "githubReview": posted.get("html_url")}
