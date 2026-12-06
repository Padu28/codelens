"""Unified-diff parser (the format of `git diff` and GitHub's .diff URLs)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")

LANGS = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".ts": "typescript", ".tsx": "typescript",
    ".java": "java", ".cs": "csharp", ".go": "go", ".rb": "ruby", ".php": "php", ".cpp": "cpp", ".c": "c",
    ".sql": "sql", ".yml": "yaml", ".yaml": "yaml", ".json": "json", ".sh": "shell", ".kt": "kotlin", ".rs": "rust",
}


@dataclass
class Line:
    kind: str            # "add" | "del" | "ctx"
    text: str
    old_no: int | None
    new_no: int | None


@dataclass
class Hunk:
    header: str
    old_start: int
    new_start: int
    section: str
    lines: list[Line] = field(default_factory=list)


@dataclass
class FileDiff:
    old_path: str
    new_path: str
    status: str = "modified"   # added | deleted | modified | renamed
    hunks: list[Hunk] = field(default_factory=list)
    binary: bool = False

    @property
    def path(self) -> str:
        return self.new_path if self.new_path != "/dev/null" else self.old_path

    @property
    def language(self) -> str:
        m = re.search(r"\.[A-Za-z0-9]+$", self.path)
        return LANGS.get(m.group(0).lower(), "text") if m else "text"

    def added(self):
        for h in self.hunks:
            for ln in h.lines:
                if ln.kind == "add":
                    yield ln

    def stats(self):
        add = sum(1 for h in self.hunks for ln in h.lines if ln.kind == "add")
        rem = sum(1 for h in self.hunks for ln in h.lines if ln.kind == "del")
        return add, rem


def _strip(p: str) -> str:
    p = p.strip().split("\t")[0]
    if p.startswith(('"a/', '"b/')):
        p = p.strip('"')
    return p[2:] if p.startswith(("a/", "b/")) else p


def parse_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    hunk: Hunk | None = None
    old_no = new_no = 0
    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            m = re.match(r"diff --git (\S+) (\S+)", raw)
            a, b = (m.group(1), m.group(2)) if m else ("a/?", "b/?")
            cur = FileDiff(_strip(a), _strip(b))
            files.append(cur)
            hunk = None
            continue
        if raw.startswith("--- ") and (hunk is None or not hunk.lines or raw.startswith("--- a/") or raw.startswith("--- /dev/null")):
            if cur is None:  # plain `diff -u` output without the git header
                cur = FileDiff("", "")
                files.append(cur)
            cur.old_path = _strip(raw[4:])
            if cur.old_path == "/dev/null":
                cur.status = "added"
            hunk = None
            continue
        if raw.startswith("+++ ") and cur is not None and hunk is None:
            cur.new_path = _strip(raw[4:])
            if cur.new_path == "/dev/null":
                cur.status = "deleted"
            elif cur.old_path and cur.old_path not in ("/dev/null", cur.new_path) and cur.status == "modified":
                cur.status = "renamed"
            continue
        if cur is None:
            continue
        if raw.startswith("new file mode"):
            cur.status = "added"
        elif raw.startswith("deleted file mode"):
            cur.status = "deleted"
        elif raw.startswith("Binary files"):
            cur.binary = True
        m = HUNK_RE.match(raw)
        if m:
            hunk = Hunk(raw, int(m.group(1)), int(m.group(3)), m.group(5).strip())
            cur.hunks.append(hunk)
            old_no, new_no = int(m.group(1)), int(m.group(3))
            continue
        if hunk is None:
            continue
        if raw.startswith("+"):
            hunk.lines.append(Line("add", raw[1:], None, new_no)); new_no += 1
        elif raw.startswith("-"):
            hunk.lines.append(Line("del", raw[1:], old_no, None)); old_no += 1
        elif raw.startswith(" ") or raw == "":
            hunk.lines.append(Line("ctx", raw[1:] if raw else "", old_no, new_no)); old_no += 1; new_no += 1
        # "\ No newline at end of file" is ignored
    return [f for f in files if f.hunks or f.binary or f.status in ("added", "deleted")]


def to_json(files: list[FileDiff]) -> list[dict]:
    out = []
    for f in files:
        add, rem = f.stats()
        out.append({
            "path": f.path, "oldPath": f.old_path, "status": f.status, "language": f.language,
            "binary": f.binary, "additions": add, "deletions": rem,
            "hunks": [{"header": h.header, "section": h.section,
                       "lines": [{"k": ln.kind, "t": ln.text, "o": ln.old_no, "n": ln.new_no} for ln in h.lines]}
                      for h in f.hunks],
        })
    return out
