"""
Deterministic static checks that run on every *added* line of a diff.

They are fast, free, explainable and never hallucinate, so they run first. The LLM pass
(llm.py) then focuses on what rules cannot see – logic errors, naming, design – and is told
which issues were already found so it does not repeat them.
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass

from .diff import FileDiff

SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2, "info": 3}


@dataclass
class Finding:
    path: str
    line: int
    severity: str     # critical | major | minor | info
    category: str     # security | bug | performance | maintainability | style
    rule: str
    message: str
    suggestion: str = ""
    source: str = "rules"   # rules | llm
    confidence: float = 0.9

    def to_dict(self):
        return asdict(self)


@dataclass
class Rule:
    id: str
    pattern: re.Pattern
    langs: tuple[str, ...] | None
    severity: str
    category: str
    message: str
    suggestion: str = ""
    exclude: re.Pattern | None = None


def R(id, regex, langs, severity, category, message, suggestion="", exclude=None, flags=0):
    return Rule(id, re.compile(regex, flags), langs, severity, category, message, suggestion,
                re.compile(exclude, flags) if exclude else None)


PY, JS = ("python",), ("javascript", "typescript")
RULES: list[Rule] = [
    # ---------------- security ----------------
    R("secret.aws-key", r"AKIA[0-9A-Z]{16}", None, "critical", "security",
      "Looks like an AWS access key is committed to source control.",
      "Revoke the key now, then load it from an environment variable or Azure Key Vault."),
    R("secret.private-key", r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----", None, "critical", "security",
      "A private key is being committed.", "Remove it from the repo and its history; store it in a secret manager."),
    R("secret.hardcoded", r"""(?i)(?:^|[^a-z])(password|passwd|secret|api[_-]?key|token|access[_-]?key)\w*["']?\s*[:=]\s*["'][^"'\s]{6,}["']""",
      None, "critical", "security", "Hard-coded credential.",
      "Read secrets from configuration (env vars / Key Vault) and rotate this one.",
      exclude=r"(?i)(example|dummy|changeme|placeholder|xxx|<.*>|test)"),
    R("sql.injection-fstring", r"""(?i)\.(execute|executemany|raw|query)\(\s*f["'].*\{""", PY, "critical", "security",
      "SQL built with an f-string – SQL injection risk.",
      "Use parameters: cursor.execute(\"SELECT ... WHERE id = %s\", (user_id,))"),
    R("sql.injection-concat", r"""(?i)(select|insert|update|delete)\b.*["']\s*(\+|%)\s*\w""", None, "critical", "security",
      "SQL query assembled with string concatenation/formatting – SQL injection risk.",
      "Use parameterised queries / prepared statements."),
    R("py.eval", r"(?<![\w.])(eval|exec)\s*\(", PY, "major", "security",
      "eval/exec on dynamic input can execute arbitrary code.", "Use ast.literal_eval or an explicit parser."),
    R("py.shell-true", r"subprocess\.\w+\(.*shell\s*=\s*True", PY, "major", "security",
      "subprocess with shell=True enables shell injection.", "Pass an argument list and keep shell=False."),
    R("py.yaml-load", r"yaml\.load\((?!.*Loader\s*=\s*yaml\.SafeLoader)", PY, "major", "security",
      "yaml.load without SafeLoader can construct arbitrary objects.", "Use yaml.safe_load(...)."),
    R("py.pickle", r"pickle\.loads?\(", PY, "major", "security",
      "Unpickling untrusted data executes code.", "Use JSON, or sign and verify the payload."),
    R("tls.verify-off", r"verify\s*=\s*False|rejectUnauthorized\s*:\s*false|InsecureSkipVerify\s*:\s*true", None, "major", "security",
      "TLS certificate verification is disabled (man-in-the-middle risk).", "Remove it; trust the right CA bundle instead."),
    R("js.inner-html", r"\.innerHTML\s*=", JS, "major", "security",
      "Assigning to innerHTML with dynamic data allows XSS.", "Use textContent, or sanitise with DOMPurify.",
      exclude=r"""\.innerHTML\s*=\s*(["'])[^"'`$+]*\1\s*;?\s*$"""),
    R("js.eval", r"(?<![\w.])(eval\(|new Function\()", JS, "major", "security",
      "eval / new Function executes arbitrary code.", "Avoid dynamic code evaluation."),
    R("crypto.weak-hash", r"(?i)\b(md5|sha1)\s*\(|hashlib\.(md5|sha1)\(|createHash\(['\"](md5|sha1)['\"]\)", None, "major", "security",
      "MD5/SHA-1 are broken for security purposes.", "Use SHA-256, or bcrypt/argon2 for passwords."),
    R("http.plain", r"""["']http://(?!localhost|127\.0\.0\.1|0\.0\.0\.0)""", None, "minor", "security",
      "Plain HTTP URL – traffic is not encrypted.", "Use https://."),
    # ---------------- bugs ----------------
    R("py.bare-except", r"^\s*except\s*:", PY, "major", "bug",
      "Bare `except:` also swallows KeyboardInterrupt/SystemExit and hides bugs.", "Catch the specific exception (e.g. `except ValueError:`)."),
    R("py.except-pass", r"except[^:]*:\s*pass\b", PY, "major", "bug",
      "Exception silently ignored.", "Log it or handle it explicitly."),
    R("py.mutable-default", r"def \w+\(.*=\s*(\[\]|\{\}|set\(\))", PY, "major", "bug",
      "Mutable default argument is shared between calls.", "Default to None and create the list/dict inside the function."),
    R("py.none-compare", r"[=!]=\s*None\b", PY, "minor", "bug",
      "Compare with None using `is` / `is not`.", "Use `if x is None:`"),
    R("js.loose-eq", r"[^=!<>]==[^=]|!=[^=]", JS, "minor", "bug",
      "Loose equality (==) does type coercion ('0' == 0 is true).", "Use === / !==.", exclude=r"==\s*null"),
    R("js.var", r"(^|\s)var\s+\w", JS, "minor", "maintainability",
      "`var` is function-scoped and hoisted.", "Use const (or let)."),
    R("js.async-foreach", r"\.forEach\(\s*async\b", JS, "major", "bug",
      "forEach does not await async callbacks – errors and ordering are lost.", "Use for...of with await, or Promise.all(map(...))."),
    R("java.string-eq", r"\w+\s*==\s*\"|\"\s*==\s*\w+", ("java",), "major", "bug",
      "Strings compared with == (reference equality).", "Use .equals()."),
    R("generic.float-money", r"(?i)\b(price|amount|balance|total|cost)\w*\s*[:=]\s*float\(", None, "minor", "bug",
      "Floating point for money causes rounding errors.", "Use Decimal / integer cents."),
    # ---------------- performance ----------------
    R("perf.sleep", r"(time\.sleep|Thread\.sleep)\(\s*\d{2,}", None, "minor", "performance",
      "Long blocking sleep.", "Use a scheduler, backoff or event instead of blocking."),
    # ---------------- hygiene ----------------
    R("debug.print", r"^\s*print\(", PY, "minor", "style", "Leftover debug print.", "Use the logging module."),
    R("debug.console", r"console\.(log|debug)\(", JS, "minor", "style", "Leftover console.log.", "Remove it or use a logger."),
    R("todo", r"(?i)\b(TODO|FIXME|HACK|XXX)\b", None, "info", "maintainability",
      "Unresolved TODO/FIXME added.", "Track it in an issue and link it here."),
]

DB_CALL = re.compile(r"\.(execute|query|find|find_one|get|fetch\w*|filter|select)\(|requests\.(get|post)|fetch\(|axios\.")
LOOP = re.compile(r"^(\s*)(for\b.*:|while\b.*:|for\s*\(.*\)\s*\{|.*\.forEach\(|.*\.map\()")


def _entropy(s: str) -> float:
    counts = {c: s.count(c) for c in set(s)}
    return -sum(n / len(s) * math.log2(n / len(s)) for n in counts.values())


def analyze(files: list[FileDiff]) -> list[Finding]:
    out: list[Finding] = []
    for f in files:
        if f.binary or f.status == "deleted":
            continue
        lang = f.language
        for h in f.hunks:
            added = [ln for ln in h.lines if ln.kind == "add"]
            for ln in added:
                text = ln.text
                for rule in RULES:
                    if rule.langs and lang not in rule.langs:
                        continue
                    if rule.pattern.search(text) and not (rule.exclude and rule.exclude.search(text)):
                        out.append(Finding(f.path, ln.new_no, rule.severity, rule.category, rule.id, rule.message, rule.suggestion))
                # High-entropy string literal = probable secret, even without a telling variable name.
                for lit in re.findall(r"""["']([A-Za-z0-9+/=_\-]{32,})["']""", text):
                    if _entropy(lit) > 4.2 and not any(x.rule.startswith("secret") and x.line == ln.new_no for x in out):
                        out.append(Finding(f.path, ln.new_no, "major", "security", "secret.high-entropy",
                                           "High-entropy string literal – possibly a secret or token.",
                                           "If it is a credential, move it to a secret store.", confidence=0.6))
                if len(text) > 140 and lang != "text":
                    out.append(Finding(f.path, ln.new_no, "info", "style", "style.long-line",
                                       f"Line is {len(text)} characters long.", "Wrap it for readability.", confidence=0.8))
            out.extend(_loop_queries(f, h))
            out.extend(_deep_nesting(f, h))
    return dedupe(out)


def _loop_queries(f: FileDiff, h) -> list[Finding]:
    """N+1 pattern: a DB/HTTP call inside a newly added loop body."""
    res = []
    lines = h.lines
    for i, ln in enumerate(lines):
        if ln.kind != "add":
            continue
        m = LOOP.match(ln.text)
        if not m:
            continue
        indent = len(m.group(1))
        for body in lines[i + 1:i + 15]:
            if body.kind == "del":
                continue
            bt = body.text
            if bt.strip() and len(bt) - len(bt.lstrip()) <= indent and not bt.strip().startswith(("}", ")")):
                break
            if body.kind == "add" and DB_CALL.search(bt):
                res.append(Finding(f.path, body.new_no, "major", "performance", "perf.n-plus-one",
                                   "Database/HTTP call inside a loop (N+1 queries).",
                                   "Batch it: fetch all rows in one query (WHERE id IN (...)) before the loop.", confidence=0.7))
                break
    return res


def _deep_nesting(f: FileDiff, h) -> list[Finding]:
    for ln in h.lines:
        if ln.kind == "add" and ln.text.strip():
            expanded = ln.text.expandtabs(4)
            depth = (len(expanded) - len(expanded.lstrip())) // 4
            if depth >= 6:
                return [Finding(f.path, ln.new_no, "minor", "maintainability", "complexity.nesting",
                                f"Code is nested {depth} levels deep.", "Extract helpers or use early returns.", confidence=0.7)]
    return []


def dedupe(findings: list[Finding]) -> list[Finding]:
    seen, out = set(), []
    for x in sorted(findings, key=lambda x: (x.path, x.line, SEVERITY_ORDER[x.severity])):
        key = (x.path, x.line, x.category if x.category == "security" and x.rule.startswith("sql") else x.rule)
        if key in seen:
            continue
        seen.add(key)
        out.append(x)
    return out
