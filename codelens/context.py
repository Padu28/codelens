"""
Repository context retrieval for the reviewer.

A diff alone hides most bugs ("is this function still called with 2 args elsewhere?").
We index the repository into chunks (one per top-level function/class, or 40-line
windows) and rank them for each hunk with BM25 over code identifiers.

BM25 is a strong, explainable baseline for code search; the `Index` interface is the
same one a vector DB (embeddings + cosine similarity, e.g. Azure AI Search) would expose,
so it can be swapped without touching the reviewer.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass

CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".cs", ".go", ".rb", ".php", ".kt", ".rs", ".c", ".cpp", ".h"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", "target", "bin", "obj"}
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
DEF = re.compile(r"^(\s*)(def |class |async def |function |export (default )?(async )?function |public |private |protected |func )")
STOP = {"self", "this", "return", "import", "from", "const", "let", "var", "def", "class", "function", "true", "false",
        "none", "null", "public", "private", "static", "void", "for", "while", "else", "elif", "try", "except", "with",
        "and", "not", "the", "new", "async", "await", "export", "default", "int", "str", "string"}


def tokens(text: str) -> list[str]:
    out = []
    for t in IDENT.findall(text):
        low = t.lower()
        if low in STOP:
            continue
        out.append(low)
        # split camelCase and snake_case so "getUserById" matches "user"
        parts = re.findall(r"[a-z]+|[A-Z][a-z]*|\d+", t)
        if len(parts) > 1:
            out.extend(p.lower() for p in parts if len(p) > 2 and p.lower() not in STOP)
    return out


@dataclass
class Chunk:
    path: str
    start: int
    end: int
    text: str
    symbol: str


def chunk_file(path: str, text: str, window: int = 40) -> list[Chunk]:
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if DEF.match(ln) and len(DEF.match(ln).group(1)) == 0]
    chunks = []
    if starts:
        if starts[0] > 0:
            chunks.append(Chunk(path, 1, starts[0], "\n".join(lines[: starts[0]]), "(module header)"))
        for a, b in zip(starts, starts[1:] + [len(lines)]):
            body = lines[a:b]
            for k in range(0, len(body), 120):  # very long functions are split
                part = body[k:k + 120]
                sym = re.sub(r"[({:].*", "", lines[a].strip())[:80]
                chunks.append(Chunk(path, a + k + 1, a + k + len(part), "\n".join(part), sym))
    else:
        for a in range(0, len(lines), window):
            part = lines[a:a + window]
            chunks.append(Chunk(path, a + 1, a + len(part), "\n".join(part), f"lines {a + 1}-{a + len(part)}"))
    return chunks


class Index:
    """BM25 (k1=1.5, b=0.75) over identifier tokens."""

    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self.tf = [Counter(tokens(c.text + " " + c.path)) for c in chunks]
        self.len = [sum(t.values()) for t in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 1
        df = Counter()
        for t in self.tf:
            df.update(t.keys())
        n = len(chunks)
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}

    @classmethod
    def from_directory(cls, root: str, max_files: int = 2000, max_bytes: int = 300_000) -> "Index":
        chunks, count = [], 0
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            for fn in files:
                if os.path.splitext(fn)[1] not in CODE_EXT:
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    if os.path.getsize(full) > max_bytes:
                        continue
                    with open(full, encoding="utf-8", errors="ignore") as fh:
                        text = fh.read()
                except OSError:
                    continue
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                chunks.extend(chunk_file(rel, text))
                count += 1
                if count >= max_files:
                    return cls(chunks)
        return cls(chunks)

    def search(self, query: str, k: int = 3, exclude_path: str | None = None, k1=1.5, b=0.75) -> list[dict]:
        q = Counter(tokens(query))
        scored = []
        for i, tf in enumerate(self.tf):
            c = self.chunks[i]
            if exclude_path and c.path == exclude_path:
                continue
            s = 0.0
            for w in q:
                f = tf.get(w)
                if f:
                    s += self.idf[w] * f * (k1 + 1) / (f + k1 * (1 - b + b * self.len[i] / self.avg))
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        out = []
        for s, i in scored[:k]:
            c = self.chunks[i]
            hits = sorted({w for w in q if w in self.tf[i]}, key=lambda w: -self.idf[w])[:6]
            out.append({"path": c.path, "start": c.start, "end": c.end, "symbol": c.symbol,
                        "score": round(s, 2), "matched": hits, "snippet": "\n".join(c.text.splitlines()[:30])})
        return out
