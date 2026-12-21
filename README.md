# 🔍 CodeLens: AI pull-request reviewer

![ci](https://github.com/Padu28/codelens/actions/workflows/ci.yml/badge.svg)

CodeLens is a GitHub-integrated code reviewer. It combines **deterministic static analysis** (fast, free, never hallucinates),
**repository context retrieval** (so the reviewer sees code outside the diff) and an **optional LLM pass** for logic and design issues.
Findings appear as inline comments on the diff, next to a risk score and a verdict, and can be posted back to the PR automatically through a webhook.

> **Zero dependencies.** You only need Python 3.9 or newer. The LLM is optional. Without a key it runs in rules-only mode.

![screenshot](docs/screenshot.png)

| Pick a sample, paste a diff or a PR URL | Inline findings + retrieved repo context |
|---|---|
| ![Pick a sample, paste a diff or a PR URL](docs/new-review.png) | ![Inline findings + retrieved repo context](docs/inline-findings.png) |

## 📊 Quality evaluation (`python scripts/evaluate.py`)

Measured against hand-labelled sample PRs (`samples/labels.json`):

| Mode | Precision | Recall | F1 | Misses |
|---|---|---|---|---|
| Rules only | 1.00 | 0.89 | 0.94 | trusting a client-supplied payment amount; a cache that is never invalidated |
| Rules + LLM | run it with your key | | | these logic bugs are what the LLM pass targets |

The two misses are deliberate. They show *why* the LLM pass exists: pattern rules cannot reason about intent.
The labelled set is small. Growing it with real PRs is the obvious next step, and the script already supports that.

## ✨ Features

- **30+ static rules** covering:
  - Security: hard-coded secrets, AWS keys, private keys, high-entropy tokens, SQL injection (f-strings and concatenation), `eval`, `shell=True`, unsafe `yaml.load` and `pickle`, disabled TLS verification, `innerHTML` XSS, weak hashes, plain HTTP.
  - Bugs: bare `except`, swallowed exceptions, mutable default arguments, `== None`, loose `==` in JS, `async` inside `forEach`, Java string `==`, floats used for money.
  - Performance: **N+1 queries** (a DB or HTTP call inside a newly added loop), long sleeps.
  - Hygiene: debug prints, TODOs, deep nesting, long lines.
- **Context retrieval (RAG).** The repo is chunked per function or class and ranked with **BM25** over code identifiers, with camelCase and snake_case splitting. In the sample, the retriever surfaces `fetch_products()`, the existing batch helper that fixes the N+1 bug. The `Index` interface matches what a vector DB would expose.
- **LLM pass (optional).** It works with OpenAI, Azure OpenAI or Anthropic over plain HTTPS. The model sees the diff, the retrieved context and the issues already found by rules (so it doesn't repeat them), and must answer in strict JSON.
- **Hallucination guard.** LLM findings that point at lines this PR did not add are dropped.
- **Graceful degradation.** If the LLM fails or times out, you still get the rules-based review.
- **Cost controls.** Reviews are cached by sha256 of the diff (re-pushes are free) and rate-limited with a **token bucket** per client or repo (10 per minute, bursts allowed).
- **GitHub integration.** The webhook verifies the **HMAC signature** (constant-time compare). On PR open or update it fetches the diff, reviews it and posts one review with **inline comments on the exact lines**, using `REQUEST_CHANGES` when there are critical or major issues.
- **UI.** A GitHub-style dark diff view with inline finding cards, severity filters, a risk gauge, the verdict, a related-code panel and review history.

## 🚀 Run it

```bash
git clone https://github.com/Padu28/codelens.git
cd codelens
python -m codelens.server               # http://localhost:8080  (Windows: py -m codelens.server)
python -m unittest discover -s tests    # 14 tests
python scripts/evaluate.py              # precision / recall
```

Enable the LLM pass with **any one** of these:
```bash
set OPENAI_API_KEY=sk-...                                   # PowerShell: $env:OPENAI_API_KEY="sk-..."
set AZURE_OPENAI_ENDPOINT=https://<res>.openai.azure.com  &  set AZURE_OPENAI_KEY=...  &  set AZURE_OPENAI_DEPLOYMENT=gpt-4o-mini
set ANTHROPIC_API_KEY=...
```

Review your own work: `git diff main > my.diff`, paste it in the UI, and set the repo path to your project folder so context retrieval can use it.

### Connect it to GitHub
1. Expose the server (for example `ngrok http 8080`, or deploy it to Azure App Service).
2. In the repo, go to **Settings → Webhooks** and add `https://<host>/webhook/github`. Choose JSON, set a secret and select the *Pull requests* event.
3. Run the server with `GITHUB_TOKEN` (a fine-grained token with *Pull requests: write*) and `GITHUB_WEBHOOK_SECRET`.
4. Open a PR. CodeLens posts a review within seconds.

## 🏗 Architecture

```mermaid
flowchart LR
  GH[GitHub PR event] -->|HMAC-signed webhook| S[CodeLens server]
  UI[Web UI] -->|diff / PR URL| S
  S --> RL{Token bucket<br/>+ sha256 cache}
  RL --> P[Diff parser]
  P --> A[Static rules<br/>30+ patterns, N+1, entropy]
  P --> C[Context retriever<br/>BM25 over repo chunks]
  A & C --> L[LLM pass<br/>JSON + line guard]
  A --> M[Merge · dedupe · risk score · verdict]
  L --> M
  M --> H[(History)]
  M -->|inline comments| GH
```

**Risk score:** the sum of severity weights (critical 35, major 12, minor 3, info 1) × confidence, plus a size penalty for large PRs, capped at 100.
**Verdict:** any critical or major issue → *Request changes*; only minor issues → *Comment*; nothing → *Approve*.

### Scaling it up (interview talking points)
- **Webhook bursts:** acknowledge fast, put work on a queue (Azure Service Bus), and let workers review asynchronously. That keeps GitHub's 10-second webhook timeout safe.
- **Large monorepos:** build the index incrementally per commit, use embeddings in Azure AI Search, and retrieve per hunk instead of per file.
- **LLM cost:** cache by diff hash, send only changed hunks plus the top-K context, and use a small model first with escalation for risky files.
- **Quality loop:** track which comments developers resolve vs. dismiss, and feed that back into rule weights and few-shot examples.

## 📄 Resume bullets
- Built a GitHub-integrated AI code reviewer in Python. It combines **30+ static analysis rules**, **BM25 retrieval of repository context** and an optional LLM pass (OpenAI / Azure OpenAI / Anthropic), and posts inline review comments through HMAC-verified webhooks.
- Reached **precision 1.00 and recall 0.89** on a hand-labelled PR set with rules alone. Used the LLM pass for logic bugs, protected by a hallucination guard that drops comments on lines the PR didn't change.
- Added production safeguards: **sha256 diff caching, per-repo token-bucket rate limiting, graceful degradation when the LLM fails**, review history and a risk score with verdicts.

## 🗂 Structure
```
codelens/diff.py        unified-diff parser (line numbers, renames, new/deleted files)
codelens/analyzers.py   static rules, N+1 detection, entropy-based secret detection
codelens/context.py     repo chunking + BM25 retrieval
codelens/llm.py         provider clients, prompt, JSON parsing + hallucination guard
codelens/reviewer.py    pipeline, cache, rate limiter, risk score, history
codelens/github.py      webhook verification, PR diff fetch, posting reviews
codelens/server.py      HTTP API + UI
samples/                demo repo, example PR diffs, labels for evaluation
scripts/evaluate.py     precision / recall
tests/                  unittest suite
```
