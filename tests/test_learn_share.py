import json
import os
import runpy
import subprocess
import sys
import time
from unittest.mock import patch

from test_learn import CLI, Project


class Share(Project):
    def setUp(self):
        super().setUp()
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        gh = self.root / "gh"
        gh.write_text(f"#!{sys.executable}\n" + r"""
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
if sys.argv[1:3] == ["auth", "status"]:
    if os.environ.get("GH_CASE") == "expired-secondary" and "--active" not in sys.argv:
        sys.exit(1)
    sys.exit(1 if os.environ.get("GH_CASE") == "no-auth" else 0)
path = sys.argv[sys.argv.index("--method") + 2].split("/contents/")[1]
def output(status, body):
    if "--include" in sys.argv:
        print(f"HTTP/2.0 {status} Response\r\nContent-Type: application/json\r\n\r\n" + json.dumps(body))
    else:
        print(json.dumps(body))
if "PUT" in sys.argv:
    body = json.load(sys.stdin)
    mode = os.environ.get("GH_CASE")
    if mode in ("unauthorized", "forbidden", "rate"):
        status = 401 if mode == "unauthorized" else 403
        message = {"unauthorized": "Bad credentials", "forbidden": "Resource not accessible by integration",
                   "rate": "API rate limit exceeded"}[mode]
        if "--include" in sys.argv:
            print(f"HTTP/2.0 {status} Error\r\nContent-Type: application/json\r\n\r\n" +
                  json.dumps({"message": message, "status": str(status)}))
        sys.exit(1)
    with (root / "requests").open("a") as f:
        print(json.dumps(body), file=f)
    if mode == "hold":
        import time
        (root / "started").touch()
        deadline = time.monotonic() + 8
        while not (root / "release").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    if os.environ.get("DROP_REPLY"):
        sys.exit(1)
    output(201, {"content":{"path": path}, "commit":{"sha":"created"}})
else:
    if (root / "started").exists() and not (root / "release").exists():
        sys.exit(1)
    if not (root / "requests").exists():
        sys.exit(1)
    body = json.loads((root / "requests").read_text())
    output(200, {"path":path,"content":body["content"]})
""")
        gh.chmod(0o700)
        self.ident = self.repeat("browser", "frontend-build")
        self.target = ("share", self.ident, "--repo", "demo/skills")
        self.requests = self.root / "requests"
        (self.cwd / "card.py").write_text("value = 1\n")
        (self.cwd / "test_card.py").write_text("from card import value\nassert value == 1\n")

    def accept_browser(self):
        return self.call("accept", self.ident, "--path", "card.py", "--test", "test_card.py")

    def test_separate_bound_approval_no_project_data_or_overwrite(self):
        self.call(*self.target, code=2)
        self.accept_browser()
        preview = self.call(*self.target)
        self.assertNotIn(self.ident, preview["content"])
        self.assertNotIn(str(self.root), preview["content"])
        self.call("share", self.ident, "--repo", "other/project", "--confirm", preview["digest"], code=2)
        self.assertFalse(self.requests.exists())
        self.call(*self.target, "--confirm", preview["digest"])
        self.call(*self.target, "--confirm", preview["digest"])
        request = json.loads(self.requests.read_text())
        self.assertNotIn("sha", request)
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)

    def test_unknown_delivery_requires_readback_and_never_repeats_put(self):
        self.accept_browser()
        token = self.call(*self.target)["digest"]
        self.call(*self.target, "--confirm", token, DROP_REPLY="1", code=2)
        self.call(*self.target, "--confirm", token, code=2)
        self.assertEqual(self.call(*self.target, "--reconcile")["status"], "published")
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)

    def test_authorization_rejection_requires_fresh_preview_and_confirmation(self):
        self.accept_browser()
        token = self.call(*self.target)["digest"]
        for mode in ("no-auth", "unauthorized", "forbidden"):
            self.call(*self.target, "--confirm", token, GH_CASE=mode, code=2)
            self.call(*self.target, "--confirm", token, code=2)
            self.assertFalse(self.requests.exists())
            self.assertEqual(self.call(*self.target)["digest"], token)
        self.call(*self.target, "--confirm", token, GH_CASE="expired-secondary")
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)

    def test_rate_limit_and_missing_readback_never_allow_another_write(self):
        self.accept_browser()
        token = self.call(*self.target)["digest"]
        self.call(*self.target, "--confirm", token, GH_CASE="rate", code=2)
        self.call(*self.target, "--reconcile", code=2)
        self.call(*self.target, "--confirm", token, code=2)
        self.assertFalse(self.requests.exists())

    def test_non_builtin_trigger_cannot_be_shared(self):
        self.accept_browser()
        state_file = next(self.home.rglob("state.json"))
        state = json.loads(state_file.read_text())
        state["rules"][self.ident]["after"] = "private project text"
        state_file.write_text(json.dumps(state))
        self.call(*self.target, code=2)
        self.assertFalse(self.requests.exists())

    def test_concurrent_confirmation_and_readback_do_not_repeat_write(self):
        self.accept_browser()
        token = self.call(*self.target)["digest"]
        proc = subprocess.Popen([sys.executable, "-B", CLI, "learn", *self.target, "--confirm", token],
                                cwd=self.cwd, env={**self.env, "GH_CASE": "hold"},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not (self.root / "started").exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue((self.root / "started").exists())
            self.call(*self.target, code=2)
            self.call(*self.target, "--confirm", token, code=2)
            self.call(*self.target, "--reconcile", code=2)
        finally:
            (self.root / "release").touch()
            stdout, stderr = proc.communicate(timeout=12)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertEqual(json.loads(stdout)["status"], "published")
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)

    def test_put_timeout_is_uncertain_and_never_retried(self):
        deliver = runpy.run_path(str(CLI.parents[1] / "aops_tools/learn_share.py"))["deliver"]
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if "PUT" in command:
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            return subprocess.CompletedProcess(command, 0)

        with patch("subprocess.run", side_effect=run):
            outcome = deliver("/fake/gh", {"repo": "demo/skills", "path": "skill", "content": "text"},
                              False, self.cwd)
        self.assertEqual(outcome, "unknown")
        self.assertEqual(len(calls), 2)
        self.assertIn("PUT", calls[1])
