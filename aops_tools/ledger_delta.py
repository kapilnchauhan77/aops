"""Evidence reuse for the pinned 100x ledger. Never import code from a project."""
import ast
import csv
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile


LIMIT = 4 * 1024 * 1024
FORMAT = 1
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read(root, name, optional=False):
    if not name or any(p in {"", ".", ".."} for p in name.split("/")) or "\\" in name:
        raise ValueError("Expected a repository-relative file")
    path = root
    for part in name.split("/"):
        path = path / part
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if optional:
                return b""
            raise
        if stat.S_ISLNK(mode):
            raise ValueError("Cannot use symlinks as evidence")
    if not stat.S_ISREG(mode):
        raise ValueError("Expected a regular file")
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Evidence file is too large for function scopes")
    return data


def references(nodes, routed=False):
    names = set()
    handlers = set()
    for parent in nodes:
        for node in ast.walk(parent):
            # An explicitly selected argparse command follows its own handler.
            # Keep the parser, the registration and all other direct calls.
            if (routed and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "set_defaults"):
                handlers.update(k.value for k in node.keywords if k.arg == "fn")
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node not in handlers:
                if node.id in {"globals", "eval", "exec", "locals", "vars", "__import__"}:
                    return None
                names.add(node.id)
            if isinstance(node, ast.Attribute):
                if node.attr in {"__dict__", "__globals__", "modules", "_getframe"}:
                    return None
                names.add(node.attr)
            if isinstance(node, ast.ImportFrom) and any(n.name == "*" for n in node.names):
                return None
    return names


class Module:
    """Keep module initialization, signatures and all reachable definitions.

    The declared roots describe the entry points under test. Omit only the
    bodies of unrelated plain functions. Decorators execute at import time.
    Treat classes as units and follow references through recursion and aliases.
    """

    def __init__(self, raw):
        tree = ast.parse(raw.decode("utf-8"))
        # Use source bytes, not ast.dump, whose format differs across Python
        # versions. AST offsets are UTF-8 byte offsets within each line.
        offsets = [0]
        for line in raw.split(b"\n"):
            offsets.append(offsets[-1] + len(line) + 1)
        frame = hashlib.sha256()
        start = 0

        def extract(begin, end):
            nonlocal start
            left = offsets[begin.lineno - 1] + begin.col_offset
            right = offsets[end.end_lineno - 1] + end.end_col_offset
            frame.update(raw[start:left] + b"\0")
            start = right
            return digest(raw[left:right])
        # Parsing alone accepts e.g. 'break' at function scope.
        compile(tree, "<scope>", "exec", dont_inherit=True)
        self.edges = {}
        self.routes = {}
        self.bodies = {}
        common = []
        literals = {}
        for node in tree.body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)):
                name = node.targets[0].id
                if name in self.edges:
                    raise ValueError("Ambiguous Python definition")
                self.edges[name] = set()
                literals[name] = extract(node.value, node.value)
                node.value = ast.Constant(value=None)
                common.append(node)
                continue
            if not isinstance(node, (*FUNCTION, ast.ClassDef)):
                common.append(node)
                continue
            if node.name in self.edges:
                raise ValueError("Ambiguous Python definition")
            self.edges[node.name] = references([node])
            if isinstance(node, FUNCTION) and any(
                    isinstance(v, ast.Attribute) and v.attr == "set_defaults" for v in ast.walk(node)):
                self.routes[node.name] = references([node], routed=True)
            if isinstance(node, ast.ClassDef) or node.decorator_list:
                common.append(node)
                continue
            self.bodies[node.name] = extract(node.body[0], node.body[-1])
            node.body = []
            common.append(node)
        self.bodies.update(literals)
        frame.update(raw[start:])
        self.frame = frame.hexdigest()
        self.shared = references(common)

    def fingerprint(self, symbols):
        parser = None
        if isinstance(symbols, dict) and set(symbols) == {"roots", "parser"}:
            parser = symbols["parser"]
            if not isinstance(parser, str) or parser not in self.routes:
                raise ValueError("Expected a known argparse dispatcher")
            symbols = symbols["roots"]
        if not isinstance(symbols, list) or not symbols or not all(
                isinstance(s, str) and s in self.edges for s in symbols):
            raise ValueError("Expected known top-level Python symbols")
        if self.shared is None:
            raise ValueError("Dynamic namespace access requires file coverage")
        visited = set()
        pending = set(symbols) | self.shared.intersection(self.edges)
        while pending:
            symbol = pending.pop()
            visited.add(symbol)
            deps = self.routes[symbol] if symbol == parser else self.edges[symbol]
            if deps is None:
                raise ValueError("Dynamic namespace access requires file coverage")
            pending.update(deps.intersection(self.edges) - visited)
        return [self.frame, {s: self.bodies[s] for s in visited if s in self.bodies}]


def object_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key in scope file")
    return obj


def decode(data):
    value = json.loads(data, object_pairs_hook=object_pairs)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


class Scopes:
    """Only the normal run and sync operations can advance a whole-file proof."""

    def __init__(self, root):
        self.root = root
        self.data = read(root, "verify/impact.json", optional=True)
        self.ledger = read(root, "verify/ledger.tsv")
        self.rows = {r["id"]: r for r in csv.DictReader(
            io.StringIO(self.ledger.decode()), delimiter="\t", quoting=csv.QUOTE_NONE)}
        doc = decode(self.data) if self.data else {"version": FORMAT, "rules": {}}
        self.rules = doc.get("rules")
        if doc.get("version") != FORMAT or not isinstance(self.rules, dict):
            raise ValueError("Invalid verify/impact.json")
        self.files = {}
        self.modules = {}
        self.hashes = {}

    def fingerprint(self, ident, symbols, *, changes_only=False):
        row = self.rows[ident]
        files = {v.strip().removeprefix("./") for v in row["covers"].split(",")}
        if not isinstance(symbols, dict) or len(symbols) != 1 or not symbols.keys() <= files:
            raise ValueError("Name one covered Python file per rule. Other covered files stay whole.")
        full = hashlib.sha256()
        inputs = {}
        for name in sorted(files):
            if name not in self.files:
                self.files[name] = read(self.root, name)
            raw = self.files[name]
            full.update(name.encode() + b"\0")
            full.update(raw)
            full.update(b"\0")
        current = full.hexdigest()[:16]
        if changes_only and current == row["covers_hash"]:
            return None, current
        for name in sorted(files):
            raw = self.files[name]
            if name in symbols:
                if name not in self.modules:
                    self.modules[name] = Module(raw)
                inputs[name] = self.modules[name].fingerprint(symbols[name])
            else:
                if name not in self.hashes:
                    self.hashes[name] = digest(raw)
                inputs[name] = self.hashes[name]
        red = read(self.root, row["red"] or "verify/red/" + ident + ".txt")
        seal = digest(encode([FORMAT, row, symbols, inputs, digest(red)]))
        return seal, current

    def candidates(self):
        result = {}
        for ident, rec in self.rules.items():
            row = self.rows.get(ident)
            if not row or row["status"] != "holds" or not row["ran_hash"] or row["covers_hash"] != row["ran_hash"]:
                continue
            try:
                seal, current = self.fingerprint(ident, rec["symbols"], changes_only=True)
                if current != row["covers_hash"] and rec["seal"] == seal:
                    result[ident] = current
            except (KeyError, OSError, TypeError, ValueError, SyntaxError, RecursionError, IndexError, OverflowError):
                # Missing sources, unsupported constructs and bad metadata all
                # fall back to the pinned engine's whole-file verdict.
                continue
        return {"ledger": digest(self.ledger), "impact": digest(self.data), "rows": result}

    def bind(self, changes, eligible):
        if not changes:
            return
        for ident, symbols in changes.items():
            if ident not in eligible:
                raise ValueError("Scope requires a current, green, synced check: " + ident)
            seal, current = self.fingerprint(ident, symbols)
            row = self.rows[ident]
            if current != row["covers_hash"] or current != row["ran_hash"]:
                raise ValueError("Source changed before scope binding: " + ident)
            self.rules[ident] = {"symbols": symbols, "seal": seal}
        lines = [f"  {json.dumps(k)}: {json.dumps(r, sort_keys=True)}"
                 for k, r in sorted(self.rules.items())]
        text = ('{"version": %d, "rules": {\n' % FORMAT + ",\n".join(lines) + "\n}}\n").encode()
        if text == self.data:
            return
        dest = self.root / "verify/impact.json"
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            tmp.write(text)
        try:
            if (self.ledger != read(self.root, "verify/ledger.tsv")
                    or self.data != read(self.root, "verify/impact.json", optional=True)):
                raise ValueError("Concurrent ledger update. Inspect status again.")
            os.replace(tmp.name, dest)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def candidates(root):
    try:
        if (root / "verify/impact.json").is_file():
            return Scopes(root).candidates()
    except (OSError, KeyError, ValueError, TypeError, RecursionError, csv.Error):
        pass
    return {}


# The read-only probe never runs this program. Only an explicit verify run or
# sync enters this path. Use the installed verifier for execution and history.
BATCH = r"""
import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';
const api = await import(process.argv[1]+'/lib/verify.mjs');
const job = JSON.parse(fs.readFileSync(0, 'utf8'));
const root = process.cwd();
const file = api.ledgerFile(root);
function unchanged() {
  if (createHash('sha256').update(fs.readFileSync(file)).digest('hex') !== job.ledger)
    throw Error('Ledger changed. Run verify plan again.');
}
unchanged();
const rows = api.readLedger(root);
const selected = rows.filter(r => Object.hasOwn(job.targets,r.id));
if (selected.length !== Object.keys(job.targets).length) throw Error('Check list changed');
function stable(row) {
  const now = api.hashCovers(root,api.splitCovers(row.covers));
  if (now.missing.length || job.targets[row.id] !== now.hash)
    throw Error('Inputs changed for ' + row.id + '. Run verify plan again.');
}
for (const row of selected) {
  unchanged();
  stable(row);
  if (job.action === 'run') {
    console.log('$ ' + row.command);
    const result = api.runRow(root,row);
    stable(row);
    console.log((result.ok ? 'pass  ' : 'FAIL  ') + row.id + '. ' + result.note);
    if (!result.ok) {
      process.exitCode = 1;
      console.log(result.output.trim().split('\n').slice(-15).join('\n'));
    } else if (row.ran_hash !== row.covers_hash) console.log('needs sync  ' + row.id);
  } else {
    const {errors} = api.syncRow(root,row,job.note);
    if (errors.length) throw Error(errors.join('. '));
    if (job.scoped.includes(row.id)) {
      const checked = api.rowState(root,row);
      if (checked.state !== 'holds' || checked.by !== 'tool')
        throw Error('Cannot refresh scope without machine-checked evidence for ' + row.id);
    }
    console.log('synced  ' + row.id);
  }
}
for (const row of selected) stable(row);
const stage = fs.mkdtempSync(path.join(root,'verify','.delta-'));
try {
  api.writeLedger(stage,rows);
  unchanged();
  fs.renameSync(api.ledgerFile(stage),file);
} finally { fs.rmSync(stage,{recursive:true,force:true}); }
"""


def dispatch(root, args, probe, node, suite, env):
    """Serialize updates without creating lock files or delaying readers."""
    for i, value in enumerate(args):
        if value == "--root" and i + 1 < len(args):
            root = Path(args[i + 1]).resolve()
            args = args[:i] + args[i + 2:]
            break
        if value.startswith("--root="):
            root = Path(value.split("=", 1)[1]).resolve()
            args = args[:i] + args[i + 1:]
            break
    if args and args[0] not in {"plan", "status", "scope", "run", "sync"}:
        return None
    if not args or args[0] not in {"scope", "run", "sync"}:
        return execute(root, args, probe, node, suite, env)
    if not (root / "verify/ledger.tsv").is_file():
        raise ValueError("No properties in the ledger. Add one with verify add.")
    fd = os.open(root / "verify", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another verification is updating the ledger. Check verify plan when it finishes.")
        return execute(root, args, probe, node, suite, env)
    finally:
        os.close(fd)


def execute(root, args, probe, node, suite, env):
    """Return None only for an operation owned by the original 100x CLI."""
    verb = args[0] if args else "status"
    impact = root / "verify/impact.json"
    if verb == "status" and (len(args) > 1 or not (root / "verify/ledger.tsv").is_file()):
        return None
    if verb == "run" and len(args) > 2:
        raise ValueError("Use verify run, verify run --changed, or verify run ID.")
    if verb == "scope" and (len(args) != 3 or args[1] != "--file"):
        raise ValueError("Use verify scope --file PATH with a JSON map of rule IDs to source symbols.")
    if verb == "sync" and (len(args) != 4 or args[2] != "--note"):
        if len(args) == 3 and args[2].startswith("--note="):
            args = [*args[:2], "--note", args[2][7:]]
        else:
            raise ValueError("Use verify sync ID or --changed followed by --note TEXT.")
    if verb not in {"status", "run", "plan", "scope", "sync"}:
        return None
    if verb == "plan" and len(args) != 1:
        raise ValueError("Use verify plan without arguments.")
    data = probe(root, [], plan=True)
    rows = data["plan"]
    if not rows:
        raise ValueError("No properties in the ledger. Add one with verify add.")
    if verb == "plan":
        print(json.dumps({k: data[k] for k in ("counts", "reused", "plan")}, indent=2))
        return 0
    if verb == "status":
        for key, row in rows.items():
            label = "reused" if key in data["reused"] else row["state"]
            print(f"{label:<11}{key}  {row['kind']}, {row['level']}  {row['why']}")
        for name in ("manual", "older"):
            if data[name]:
                print(name + "  " + ", ".join(data[name]))
        return int(bool(data["needs"]))
    if verb == "scope":
        changes = decode(Path(args[2]).read_bytes())
        if not changes:
            raise ValueError("The scope file has no rules")
        Scopes(root).bind(changes, {k for k, r in rows.items() if r["fresh"]})
        print(f"Bound {len(changes)} rule(s) to current green evidence.")
        return 0
    if verb == "run" and len(args) == 2 and args[1] != "--changed":
        key = args[1]
        if key not in rows or rows[key]["state"] == "waived":
            raise ValueError("Expected an existing, non-waived rule.")
        row = rows[key]
        if row["action"] == "blocked":
            raise ValueError("Check the missing inputs or failing evidence for " + key)
        # A named run can refresh a reused row for strict release acceptance.
        targets = {key: row["hash"]} if row["action"] == "run" or key in data["reused"] else {}
        rows = {key: row}
    elif verb == "sync" and args[1] != "--changed":
        if args[1] not in rows:
            raise ValueError("Unknown rule")
        if rows[args[1]]["action"] != "sync":
            if rows[args[1]]["state"] == "holds":
                print("Already current. No sync needed.")
                return 0
            raise ValueError("The rule needs a current green run and failing evidence before sync.")
        targets = {args[1]: rows[args[1]]["hash"]}
        rows = {args[1]: rows[args[1]]}
    else:
        targets = {k: r["hash"] for k, r in rows.items() if r["action"] == verb}
    if verb == "sync" and len(args[3].strip()) < 12:
        raise ValueError("Say what you checked and why the rule still applies.")
    saved = len(set(rows).intersection(data["reused"]) - targets.keys())
    print(f"{verb} {len(targets)} of {len(rows)}. Reused {saved} by scope.", flush=True)
    if not targets:
        pending = [k for k, r in rows.items() if r["action"] in ("blocked", "run", "sync")]
        if pending:
            print("Still needs attention: " + ", ".join(pending))
        return int(any(r["action"] == "blocked" or (verb == "sync" and r["action"] == "run")
                       for r in rows.values()))
    previous = None
    if verb == "sync" and impact.is_file():
        previous = Scopes(root)
        if digest(previous.ledger) != data["ledger"]:
            raise ValueError("Ledger changed before sync. Inspect verify plan.")
    scoped = [k for k in targets if previous and k in previous.rules]
    request = dict(action=verb, targets=targets, ledger=data["ledger"], scoped=scoped,
                   note=args[3] if verb == "sync" else "")
    result = subprocess.run([node, "--input-type=module", "-e", BATCH, suite.as_uri()],
                            input=json.dumps(request), text=True, cwd=root, env=env)
    if result.returncode:
        return result.returncode
    if scoped:
        # The writer already checked the synced rows using native rowState.
        # Only covers_hash can change in a sync. Compare every other field
        # before binding instead of spawning a second whole-project probe.
        scopes = Scopes(root)
        if scopes.data != previous.data:
            raise ValueError("Scopes changed during sync. Check the scope map before binding it again.")
        eligible = {k for k in scoped if scopes.rows.get(k) == dict(previous.rows[k], covers_hash=targets[k])}
        scopes.bind({k: previous.rules[k]["symbols"] for k in scoped}, eligible)
    return int(any(r["action"] == "blocked" or (verb == "sync" and r["action"] == "run")
                   for r in rows.values()))
