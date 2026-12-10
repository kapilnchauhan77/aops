#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
demo_dir="$(mktemp -d "${TMPDIR:-/tmp}/aops-demo.XXXXXXXX")"
trap 'rm -rf -- "$demo_dir"' EXIT

cat > "$demo_dir/mock-agent" <<'PY'
#!/usr/bin/env python3
import sys

prompt = sys.stdin.read()
sample = prompt.split("[task]\n", 1)[1].strip()
if sys.argv[1] == "fail":
    print("CANNOT: the first mock is configured to fail")
    sys.exit(1)

if "[handoff]" not in prompt or "the first mock is configured to fail" not in prompt:
    sys.exit("The fallback received no reason from the first attempt.")
print(sample.upper())
PY
chmod +x "$demo_dir/mock-agent"

cat > "$demo_dir/operators.yaml" <<'YAML'
operators:
  first-mock:
    enabled: true
    cli: mock-agent
    invoke:
      argv: [fail]
      stdin: prompt
      access:
        write: []
    models:
      - id: local
    accounts:
      - name: default
  second-mock:
    enabled: true
    cli: mock-agent
    invoke:
      argv: [answer]
      stdin: prompt
      access:
        write: []
    models:
      - id: local
    accounts:
      - name: default
YAML

cat > "$demo_dir/routing.yaml" <<'YAML'
task_types:
  demo:
    access: write
    route:
      - operator: first-mock
        model: local
      - operator: second-mock
        model: local
YAML
printf '%s\n' 'hello from aops' > "$demo_dir/sample.txt"

env -i HOME="$demo_dir" PATH="$demo_dir:$PATH" AOPS_HOME="$demo_dir" AOPS_NO_DISCOVER=1 \
  "$repo_dir/bin/aops" run --task-type demo --cwd "$demo_dir" \
  --prompt-file "$demo_dir/sample.txt" --max-wait 0 --timeout 5 --quiet --json > "$demo_dir/result.json"

python3 - "$demo_dir/result.json" <<'PY'
import json
import sys

with open(sys.argv[1]) as result_file:
    result = json.load(result_file)

attempts = [(attempt["operator"], attempt["outcome"]) for attempt in result["attempts"]]
if attempts != [("first-mock", "cannot"), ("second-mock", "ok")]:
    sys.exit(f"Unexpected attempts: {attempts}")
if not result["ok"] or result["operator"] != "second-mock" or result["answer"] != "HELLO FROM AOPS":
    sys.exit("The fallback did not return the expected answer.")
for operator, outcome in attempts:
    print(f"{operator}: {outcome}")
print(result["answer"])
PY
