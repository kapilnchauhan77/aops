# aops

aops routes tasks across agent CLIs such as Codex and Claude Code. Give it a brief, a task type, and a working directory. It tries operators in order, passes failure context to the next worker when available, and records each attempt. Its review command excludes the builder and checks for a reviewer verdict.

[![The real aops router hands a task from one local mock operator to another](docs/fallback-demo.gif)](https://youtu.be/xWbYDPRttZw)

## Try it offline

Run the demo from the checkout root.

```sh
bash examples/demo.sh
```

```text
first-mock: cannot
second-mock: ok
HELLO FROM AOPS
```

The demo runs the real `bin/aops` with two local mock operators in a temporary directory. The first exits with a `CANNOT:` handoff. The second checks that it received the reason and returns the uppercase sample. The demo cleans up its config and logs on exit. It needs no network, credentials, or agent CLI.

The router targets macOS and Linux, including Linux under WSL, and uses Python 3.10+ with its standard library. Native Windows is unsupported. The demo uses Bash. Git is required for reviews that collect a Git diff.

[Watch the 52-second walkthrough on YouTube](https://youtu.be/xWbYDPRttZw) or [download both demo videos](https://github.com/kapilnchauhan77/aops/releases/tag/v0.1.0).

## Configure your CLIs

From the checkout root, add `bin` to your shell's `PATH` and copy the starter files into a fresh private directory. This leaves any existing aops setup intact.

```sh
export PATH="$PWD/bin:$PATH"
aops_config="$(mktemp -d "${TMPDIR:-/tmp}/aops-config.XXXXXXXX")" &&
  cp examples/operators.yaml examples/routing.yaml "$aops_config/" &&
  export AOPS_HOME="$aops_config" AOPS_NO_DISCOVER=1 &&
  aops validate &&
  aops routes
```

`AOPS_HOME` selects the active config and state directory. When unset, aops uses `~/.agent-ops`. For a persistent setup, move the temporary directory to a new path outside the checkout. In new shells, export that path as `AOPS_HOME` along with `AOPS_NO_DISCOVER=1`.

The [operator examples](examples/operators.yaml) start disabled, so validation warns about inactive routes. Install and authenticate each CLI you want to use, then run its enable command. Codex uses the CLI's configured model and `default` is a routing label. Claude Code uses the `sonnet` alias. Both use the CLI's own login. [Codex CLI reference](https://learn.chatgpt.com/docs/developer-commands?surface=cli), [Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference).

```sh
aops operator enable codex
aops operator enable claude
aops health --quick
```

`health --quick` checks CLI availability without making a model call. The next examples may use your provider account. Run the review example with both operators enabled.

```sh
printf '%s\n' 'What license is this project released under?' |
  aops run --task-type quick-lookup --prompt-file - --cwd "$PWD" --max-wait 0 --json

aops review --builder codex --artifact LICENSE --cwd "$PWD" --max-wait 0 --json
```

Use `backend-build` with a brief and a working directory when the operator may edit files. For code review, pass the original request with `--task-file` and use `--diff-file`, `--working-tree`, or `--git-range` to supply changes. Check `ok`, `attempts`, and the answer. For review, check `verdict` too. Exit code 4 means no attempt finished successfully. A failed write attempt can leave edits in the working directory used by the next operator.

Edit `$AOPS_HOME/routing.yaml` to change the order or add task types. The registry parser accepts a YAML subset with maps, lists, and scalar flow lists. Use `aops validate` after edits. aops may try other eligible enabled operators after the listed route. Use `--exclude` to rule out specific operators or `--no-fallback` to try only the first route entry. [Sample routing table](examples/routing.yaml).

`AOPS_NO_DISCOVER=1` keeps runs on your manual registry by disabling automatic discovery. If you opt into discovery, it can inspect local CLI profiles and update the registry. `aops discover --dry-run` previews changes without a live check. Treat its output as private.

## Read and write access

`access: read` adds a read-only instruction to the prompt. The Codex example also requests its `read-only` sandbox. The Claude Code example limits built-in tools to `Read`, `Glob`, and `Grep`, skips regular MCP configs, and omits user, project, and local settings. These controls come from the agent CLIs. aops still writes its own state and logs.

Generic adapters can run with the operator's normal permissions. aops checks for read flags or a guard when selecting additional fallback operators. Explicit routes and operator pins can still launch generic adapters without either. For those adapters, configure and verify the CLI's read controls or run the worker in a sandbox that blocks writes. The optional `invoke.read_guard: sandbox-exec` requires macOS and protects the working directory and Git root from writes, subject to `read_guard_allow` exceptions. Its write restrictions apply only inside those roots.

`access: write` asks the agent to edit only task files in the working directory. The Codex example requests `workspace-write`. The Claude Code example uses its `acceptEdits` permission mode. Workspace and tool restrictions depend on the adapter and its configuration. A prompt alone does not restrict filesystem access.

## Audit data and privacy

`$AOPS_HOME/logs/` holds per-attempt stdout, stderr, and metadata. `$AOPS_HOME/ledger.jsonl` records operator and account labels, working paths, outcomes, and reported usage. Redaction is best effort. Workers can echo prompts, file contents, or secrets into logs, and the returned answer or `--out` file can include sensitive text. Agent CLIs and their providers may keep separate records.

Keep the config and audit data private and out of version control. Send only briefs, diffs, and files that every eligible operator may receive. Keep credentials in the CLI's login store or a private file referenced by an account's `env_file`.

## Install the distribute skill

If you use the Skills CLI, install the agent instructions in your project with:

```sh
npx skills add https://github.com/kapilnchauhan77/aops --skill distribute
```

Set up the `aops` executable and operator config as described above. For a manual skill install, use the steps below.

From the checkout root, copy the skill into a new directory. For Claude Code, use `$HOME/.claude/skills/distribute` in place of the Codex path below. [Codex skill install paths](https://developers.openai.com/api/reference/cli#use-the-cli-from-a-coding-agent), [Claude Code skill install paths](https://code.claude.com/docs/en/skills#where-skills-live).

```sh
skill_dir="$HOME/.agents/skills/distribute"
mkdir -p "${skill_dir%/*}" &&
  mkdir "$skill_dir" &&
  cp skills/distribute/SKILL.md "$skill_dir/"
```

Start an agent session with `aops` on `PATH` and the configured `AOPS_HOME` in its environment. Ask it to use the [distribute skill](skills/distribute/SKILL.md) for routing or independent review.

## Contributing

To report a routing problem, include your operating system, operator CLI version, and a minimal example with private data removed. For a new adapter, show its invocation, how it signals failure, and one reproducible run. [Open an issue](https://github.com/kapilnchauhan77/aops/issues).

## License

[MIT](LICENSE)
