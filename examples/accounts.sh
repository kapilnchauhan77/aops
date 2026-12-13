#!/usr/bin/env bash
# Run the real router with local stand-ins and a disposable account registry.
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "accounts.sh needs python3 3.10 or newer on PATH." >&2
  exit 1
fi

demo_dir="$(mktemp -d "${TMPDIR:-/tmp}/aops-accounts.XXXXXXXX")"
trap 'rm -rf -- "$demo_dir"' EXIT
mkdir -p "$demo_dir/bin" "$demo_dir/home" "$demo_dir/aops" "$demo_dir/work"

# Both executables log calls independently of the router's JSON receipts.
cat > "$demo_dir/bin/mock-alpha" <<'PY'
#!/usr/bin/env python3
from pathlib import Path
import sys

sys.stdin.read()
profile = sys.argv[sys.argv.index("--profile") + 1]
with Path(__file__).with_name("calls").open("a") as log:
    print(profile, file=log)
if profile == "alpha-one":
    sys.exit("429: usage limit reached")
print("CANNOT: jq is unavailable")
PY

cat > "$demo_dir/bin/mock-beta" <<'PY'
#!/usr/bin/env python3
from pathlib import Path
import json
import sys

with Path(__file__).with_name("calls").open("a") as log:
    print(sys.argv[sys.argv.index("--profile") + 1], file=log)
context, marker, task = sys.stdin.read().partition("[task]\n")
if not marker or "[handoff]" not in context or "jq is unavailable" not in context:
    sys.exit("Missing handoff reason")
request, data = task.strip().splitlines()
if request != "List the failed tests.":
    sys.exit("Missing original request")
print(", ".join(json.loads(data)["failed"]))
PY
chmod +x "$demo_dir/bin/mock-alpha" "$demo_dir/bin/mock-beta"

cat > "$demo_dir/aops/operators.yaml" <<'YAML'
operators:
  alpha-mock:
    enabled: true
    cli: mock-alpha
    invoke:
      argv: []
      stdin: prompt
      access:
        write: []
    models:
      - id: local
    accounts:
      - name: alpha-one
        account_key: login-one
        args: [--profile, alpha-one]
      - name: alpha-two
        account_key: login-two
        args: [--profile, alpha-two]
  beta-mock:
    enabled: true
    cli: mock-beta
    invoke:
      argv: []
      stdin: prompt
      access:
        write: []
    models:
      - id: local
    accounts:
      - name: beta-one
        args: [--profile, beta-one]
YAML

cat > "$demo_dir/aops/routing.yaml" <<'YAML'
task_types:
  demo:
    access: write
    route:
      - operator: alpha-mock
        model: local
      - operator: beta-mock
        model: local
YAML

cat > "$demo_dir/task.txt" <<'TASK'
List the failed tests.
{"passed":["test_search"],"failed":["test_login","test_logout"]}
TASK

run_aops() {
  env -i HOME="$demo_dir/home" PATH="$demo_dir/bin:$PATH" AOPS_HOME="$demo_dir/aops" AOPS_NO_DISCOVER=1 \
    "$repo_dir/bin/aops" run --task-type demo --cwd "$demo_dir/work" \
    --prompt-file "$demo_dir/task.txt" --max-wait 0 --timeout 10 --json "${@:2}" \
    > "$demo_dir/$1.json" 2> "$demo_dir/$1.err"
}

run_aops run1
run_aops run2

# Compare the observed recoveries with a third run that stops after its first failure.
env -i HOME="$demo_dir/home" PATH="$demo_dir/bin:$PATH" AOPS_HOME="$demo_dir/aops" AOPS_NO_DISCOVER=1 \
  "$repo_dir/bin/aops" usage --retry-budget 0 --json > "$demo_dir/replay.json"
status=0
run_aops run3 --retry-budget 0 || status=$?
if [ "$status" -ne 4 ]; then
  echo "Expected the third run to stop with exit code 4. Got $status." >&2
  exit 1
fi

python3 -I - "$demo_dir" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
steps = [("alpha-mock", "alpha-one", "quota"),
         ("alpha-mock", "alpha-two", "cannot"),
         ("beta-mock", "beta-one", "ok")]
calls = (root / "bin/calls").read_text().splitlines()
if calls != [account for _, account, _ in steps + steps[1:] + [steps[1]]]:
    sys.exit(f"Unexpected mock calls: {calls}")
if "skip alpha-mock/alpha-one: cooling down" not in (root / "run2.err").read_text():
    sys.exit("Missing cooldown for alpha-one")

for n in (1, 2):
    result = json.loads((root / f"run{n}.json").read_text())
    attempts = [(a["operator"], a["account"], a["outcome"]) for a in result["attempts"]]
    if attempts != steps[n-1:] or not result["ok"] or result["answer"] != "test_login, test_logout":
        sys.exit(f"Unexpected result in run {n}: {attempts}")
    print(f"Run {n}")
    if n == 2:
        print("  alpha-one  skipped (quota cooldown)")
    for attempt in result["attempts"]:
        status = attempt["outcome"]
        if status == "cannot":
            status += " (" + attempt["reason"] + ")"
        print(f"  {attempt['account']:<10} {status}")
    print("  Result: " + result["answer"])

group, = json.loads((root / "replay.json").read_text())["groups"]
if (group["runs"], group["affected_runs"], group["later_failed_attempts"], group["later_ok_runs"]) != (2, 2, 1, 2):
    sys.exit("The replay did not account for both recoveries")
stopped = json.loads((root / "run3.json").read_text())
if (stopped["ok"] or not stopped["retry_budget_reached"] or stopped["outcome"] != "cannot"
        or len(stopped["attempts"]) != 1):
    sys.exit("The retry limit did not stop the third run after one failure")
print("Replay with --retry-budget 0")
print("  Both runs would have stopped before beta-one succeeded.")
print("Run 3 with --retry-budget 0")
print("  alpha-two  cannot (jq is unavailable)")
print("  Stopped after one failure. No call to beta-one.")
PY
