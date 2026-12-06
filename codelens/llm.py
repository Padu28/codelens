"""
LLM review pass – optional. Works with OpenAI, Azure OpenAI or Anthropic via plain HTTPS
(urllib, no SDKs). Enabled when one of these is set:

    OPENAI_API_KEY        (+ optional OPENAI_MODEL, default gpt-4o-mini)
    AZURE_OPENAI_ENDPOINT + AZURE_OPENAI_KEY + AZURE_OPENAI_DEPLOYMENT
    ANTHROPIC_API_KEY     (+ optional ANTHROPIC_MODEL)

The model gets the diff, related repo code (from context.py) and the issues the static
rules already found, and must answer with strict JSON. Its output is validated: findings
that point at lines not added in this diff are dropped (cheap hallucination guard).
"""
from __future__ import annotations

import json
import os
import re
import urllib.request

SYSTEM = """You are a senior software engineer doing a pull-request review.
Report only real, specific problems in the ADDED lines: bugs, security issues, race conditions,
performance problems, missing error handling, unclear naming or design issues.
Do not repeat issues listed under "Already reported". Do not praise. Be concise.
Respond with JSON only: {"summary": "<2 sentences>", "findings": [{"path": str, "line": int,
"severity": "critical|major|minor|info", "category": "security|bug|performance|maintainability|style",
"message": str, "suggestion": str}]}"""


def provider_name() -> str | None:
    if os.environ.get("AZURE_OPENAI_ENDPOINT") and os.environ.get("AZURE_OPENAI_KEY"):
        return "azure-openai"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return None


def build_prompt(diff_text: str, context: list[dict], already: list[dict], max_chars: int = 24000) -> str:
    ctx = "\n\n".join(f"# {c['path']} lines {c['start']}-{c['end']} ({c['symbol']})\n{c['snippet']}" for c in context)
    done = "\n".join(f"- {f['path']}:{f['line']} {f['rule']}" for f in already) or "(none)"
    prompt = f"## Diff\n{diff_text}\n\n## Related code from the repository\n{ctx or '(none)'}\n\n## Already reported\n{done}"
    return prompt[:max_chars]


def _post(url: str, headers: dict, body: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def complete(prompt: str) -> str:
    name = provider_name()
    if name == "openai":
        model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        r = _post("https://api.openai.com/v1/chat/completions", {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
                  {"model": model, "temperature": 0.1, "response_format": {"type": "json_object"},
                   "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]})
        return r["choices"][0]["message"]["content"]
    if name == "azure-openai":
        ep = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
        dep = os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-4o-mini")
        ver = os.environ.get("AZURE_OPENAI_API_VERSION", "2024-06-01")
        r = _post(f"{ep}/openai/deployments/{dep}/chat/completions?api-version={ver}", {"api-key": os.environ["AZURE_OPENAI_KEY"]},
                  {"temperature": 0.1, "response_format": {"type": "json_object"},
                   "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]})
        return r["choices"][0]["message"]["content"]
    if name == "anthropic":
        model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5")
        r = _post("https://api.anthropic.com/v1/messages",
                  {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
                  {"model": model, "max_tokens": 2000, "system": SYSTEM, "messages": [{"role": "user", "content": prompt}]})
        return "".join(b.get("text", "") for b in r["content"])
    raise RuntimeError("no LLM provider configured")


def parse_response(text: str, added_lines: dict[str, set[int]]) -> tuple[str, list[dict]]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return "", []
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return "", []
    out = []
    for f in data.get("findings", []):
        try:
            path, line = str(f["path"]), int(f["line"])
        except (KeyError, TypeError, ValueError):
            continue
        if line not in added_lines.get(path, set()):
            continue  # points at a line this PR did not add -> likely hallucinated
        sev = f.get("severity") if f.get("severity") in ("critical", "major", "minor", "info") else "minor"
        cat = f.get("category") if f.get("category") in ("security", "bug", "performance", "maintainability", "style") else "bug"
        out.append({"path": path, "line": line, "severity": sev, "category": cat, "rule": "llm",
                    "message": str(f.get("message", ""))[:500], "suggestion": str(f.get("suggestion", ""))[:500],
                    "source": "llm", "confidence": 0.7})
    return str(data.get("summary", ""))[:600], out
