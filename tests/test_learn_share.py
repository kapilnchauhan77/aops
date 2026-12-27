import json
import os
import sys

from test_learn import Project


class Share(Project):
    def setUp(self):
        super().setUp()
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        gh = self.root / "gh"
        gh.write_text(f"#!{sys.executable}\n" + r"""
import json, os, pathlib, sys
root = pathlib.Path(os.environ["HOME"])
path = sys.argv[sys.argv.index("--method") + 2].split("/contents/")[1]
if "PUT" in sys.argv:
    body = json.load(sys.stdin)
    with (root / "requests").open("a") as f:
        print(json.dumps(body), file=f)
    if os.environ.get("DROP_REPLY"):
        sys.exit(1)
    print(json.dumps({"content":{"path": path}, "commit":{"sha":"created"}}))
else:
    body = json.loads((root / "requests").read_text())
    print(json.dumps({"path":path,"content":body["content"]}))
""")
        gh.chmod(0o700)
        self.ident = self.repeat("browser", "frontend-build")
        self.target = ("share", self.ident, "--repo", "demo/skills")
        self.requests = self.root / "requests"

    def test_separate_bound_approval_no_project_data_or_overwrite(self):
        self.call(*self.target, code=2)
        self.call("accept", self.ident)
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
        self.call("accept", self.ident)
        token = self.call(*self.target)["digest"]
        self.call(*self.target, "--confirm", token, DROP_REPLY="1", code=2)
        self.call(*self.target, "--confirm", token, code=2)
        self.assertEqual(self.call(*self.target, "--reconcile")["status"], "published")
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)
