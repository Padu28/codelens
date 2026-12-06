import hashlib
import hmac
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

from codelens import github, llm  # noqa: E402
from codelens.analyzers import analyze  # noqa: E402
from codelens.context import Index  # noqa: E402
from codelens.diff import parse_diff  # noqa: E402
from codelens.reviewer import Reviewer  # noqa: E402
from codelens.server import make_handler  # noqa: E402

SAMPLES = os.path.join(ROOT, "samples")
DEMO = os.path.join(SAMPLES, "demo-repo")


def read(name):
    with open(os.path.join(SAMPLES, name), encoding="utf-8") as f:
        return f.read()


def mini_diff(path, added_lines):
    body = "\n".join("+" + l for l in added_lines)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,0 +1,{len(added_lines)} @@\n{body}\n"


class DiffParserTests(unittest.TestCase):
    def test_line_numbers_and_stats(self):
        files = parse_diff(read("01-orders-api.diff"))
        self.assertEqual(len(files), 1)
        f = files[0]
        self.assertEqual((f.path, f.language, f.status), ("app/orders.py", "python", "modified"))
        self.assertEqual(f.stats(), (36, 2))
        added = {ln.new_no: ln.text for ln in f.added()}
        self.assertIn("cur.execute(f\"SELECT", added[23])

    def test_new_and_deleted_files(self):
        d = ("diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,2 @@\n+a = 1\n+b = 2\n"
             "diff --git a/old.js b/old.js\ndeleted file mode 100644\n--- a/old.js\n+++ /dev/null\n@@ -1 +0,0 @@\n-x()\n")
        files = parse_diff(d)
        self.assertEqual([(f.path, f.status) for f in files], [("new.py", "added"), ("old.js", "deleted")])


class AnalyzerTests(unittest.TestCase):
    def rules(self, path, lines):
        return {f.rule for f in analyze(parse_diff(mini_diff(path, lines)))}

    def test_security_rules(self):
        self.assertIn("sql.injection-fstring", self.rules("a.py", ['cur.execute(f"SELECT * FROM t WHERE id={uid}")']))
        self.assertIn("secret.aws-key", self.rules("a.py", ['KEY = "AKIAABCDEFGHIJKLMNOP"']))
        self.assertIn("py.shell-true", self.rules("a.py", ["subprocess.run(cmd, shell=True)"]))
        self.assertIn("js.inner-html", self.rules("a.js", ["el.innerHTML = userInput;"]))

    def test_no_false_positives_on_safe_code(self):
        self.assertEqual(self.rules("a.py", ['cur.execute("SELECT * FROM t WHERE id = %s", (uid,))', "if x is None:", "api_key = os.environ['API_KEY']"]), set())
        self.assertEqual(self.rules("a.js", ['el.innerHTML = "<p>Loading</p>";', "if (a === b) {}", "const x = 1;"]), set())
        self.assertEqual(analyze(parse_diff(read("03-retry-helper.diff"))), [])

    def test_rules_only_apply_to_their_language(self):
        self.assertNotIn("js.var", self.rules("a.py", ["var = 3"]))

    def test_n_plus_one(self):
        r = self.rules("a.py", ["for uid in ids:", "    user = db.execute('SELECT * FROM u WHERE id=%s', (uid,))"])
        self.assertIn("perf.n-plus-one", r)


class ContextTests(unittest.TestCase):
    def test_bm25_finds_batch_helper(self):
        idx = Index.from_directory(DEMO)
        hits = idx.search("SELECT id, name, price_cents FROM products WHERE id = %s fetchone", k=2)
        self.assertEqual(hits[0]["symbol"], "def fetch_products")


class LLMGuardTests(unittest.TestCase):
    def test_hallucinated_lines_are_dropped(self):
        text = json.dumps({"summary": "ok", "findings": [
            {"path": "a.py", "line": 3, "severity": "major", "category": "bug", "message": "real"},
            {"path": "a.py", "line": 99, "severity": "major", "category": "bug", "message": "made up"},
            {"path": "other.py", "line": 3, "severity": "major", "category": "bug", "message": "wrong file"}]})
        summary, found = llm.parse_response("Sure! " + text, {"a.py": {1, 2, 3}})
        self.assertEqual([f["message"] for f in found], ["real"])


class ReviewerTests(unittest.TestCase):
    def setUp(self):
        self.r = Reviewer(tempfile.mkdtemp())

    def test_review_verdicts(self):
        bad = self.r.review(read("01-orders-api.diff"), repo_path=DEMO, use_llm=False)
        self.assertEqual(bad["verdict"], "request_changes")
        self.assertGreater(bad["counts"]["critical"], 0)
        self.assertTrue(bad["context"])
        good = self.r.review(read("03-retry-helper.diff"), use_llm=False)
        self.assertEqual((good["verdict"], good["risk"]), ("approve", 0))

    def test_cache_and_rate_limit(self):
        d = read("02-cart-frontend.diff")
        self.assertFalse(self.r.review(d, use_llm=False, client="c")["cached"])
        self.assertTrue(self.r.review(d, use_llm=False, client="c")["cached"])  # cache hit costs no token
        results = [self.r.review(mini_diff("x.py", [f"v = {i}"]), use_llm=False, client="spam") for i in range(12)]
        self.assertEqual(results[-1].get("status"), 429)

    def test_history_persists(self):
        self.r.review(read("02-cart-frontend.diff"), use_llm=False)
        again = Reviewer(self.r.data_dir)
        self.assertEqual(len(again.history()), 1)


class GitHubTests(unittest.TestCase):
    def test_signature(self):
        body = b'{"action":"opened"}'
        sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
        self.assertTrue(github.verify_signature("s3cret", body, sig))
        self.assertFalse(github.verify_signature("s3cret", body, "sha256=deadbeef"))
        self.assertFalse(github.verify_signature("s3cret", body, None))

    def test_pr_url(self):
        self.assertEqual(github.parse_pr_url("https://github.com/microsoft/vscode/pull/12345"), ("microsoft", "vscode", 12345))
        self.assertIsNone(github.parse_pr_url("https://example.com/x"))


class ServerTests(unittest.TestCase):
    def test_http_review_and_webhook_signature(self):
        os.environ["GITHUB_WEBHOOK_SECRET"] = "abc"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Reviewer(tempfile.mkdtemp())))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            req = urllib.request.Request(base + "/api/review", data=json.dumps({"diff": read("01-orders-api.diff"), "repoPath": "demo", "useLLM": False}).encode(),
                                         headers={"Content-Type": "application/json"})
            res = json.loads(urllib.request.urlopen(req).read())
            self.assertEqual(res["verdict"], "request_changes")
            bad = urllib.request.Request(base + "/webhook/github", data=b"{}", headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=00"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(bad)
            self.assertEqual(cm.exception.code, 401)
            body = b"{}"
            sig = "sha256=" + hmac.new(b"abc", body, hashlib.sha256).hexdigest()
            ok = urllib.request.Request(base + "/webhook/github", data=body, headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": sig})
            self.assertTrue(json.loads(urllib.request.urlopen(ok).read())["pong"])
        finally:
            srv.shutdown()
            srv.server_close()
            del os.environ["GITHUB_WEBHOOK_SECRET"]


if __name__ == "__main__":
    unittest.main()
