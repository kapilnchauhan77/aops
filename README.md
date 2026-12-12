# aops

**Automatically route coding tasks across multiple AI providers, models, and accounts.**

Give aops a brief and a working directory. It chooses an available login for the task, passes failure context to the next eligible CLI, and records each attempt.

Say you have two Codex accounts and Claude Code. One account is at capacity. The other takes the task but replies `CANNOT: missing the required tool`. If Claude Code is next in your route, it gets the original brief and the reason Codex stopped.

| Goal | What aops does | What you control |
| --- | --- | --- |
| Keep work moving | Spreads concurrent runs across available accounts and skips those in cooldown. | Which accounts can run and how many tasks each can handle. |
| Catch mistakes | Excludes the builder from review and requires an explicit verdict. | The acceptance criteria, tests, and changes the reviewer sees. |
| Control cost | Records retries, time, tokens, and available USD list prices. | Which model runs first for each task type and when to allow fallback. |

[Try the offline demo](#try-the-offline-demo) · [Configure accounts](#configure-accounts) · [Review a change](#review-a-change) · [Compare costs](#compare-costs)

## Try the offline demo

You need Bash and Python 3.10+ on macOS, Linux, or WSL. The router uses the Python standard library. Once you have the checkout, the demo runs offline without API keys or agent subscriptions.

```sh
git clone https://github.com/kapilnchauhan77/aops.git
cd aops
bash examples/demo.sh
```

```text
first-mock: cannot
second-mock: ok
HELLO FROM AOPS
```

The demo runs the real router with two local mock operators. The first deliberately declines the task. The second checks that it received the reason before returning the answer. The script removes its temporary configuration and logs on exit.

[![Terminal recording of the offline handoff between two mock workers](docs/fallback-demo.gif)](https://youtu.be/xWbYDPRttZw)

[Watch the 52-second walkthrough](https://youtu.be/xWbYDPRttZw) · [Download the demos](https://github.com/kapilnchauhan77/aops/releases/tag/v0.1.0)

## Configure accounts

An **operator** is a CLI such as Codex or Claude Code. An **account** selects a login for that CLI. A **route** lists the operators and models to try for a task type.

From the checkout root, create an isolated configuration for this shell. The [example configuration](examples/operators.yaml) disables both operators by default, so validation may warn about inactive routes.

```sh
export PATH="$PWD/bin:$PATH"
aops_config="$(mktemp -d "${TMPDIR:-/tmp}/aops-config.XXXXXXXX")" &&
  cp examples/operators.yaml examples/routing.yaml "$aops_config/" &&
  export AOPS_HOME="$aops_config" AOPS_NO_DISCOVER=1 &&
  aops validate &&
  aops routes
```

Install and sign in to the CLIs you want to use. Enable only those operators. The starter routes use Codex's configured model and Claude Code's `sonnet` alias.

```sh
aops operator enable codex
aops operator enable claude
aops health --quick
```

The quick check looks for the CLI executables without calling a model. For a second Codex login, point `CODEX_HOME` at a separate profile you've already authenticated. Replace the example path with yours.

```sh
aops account add codex work --env "CODEX_HOME=$HOME/.codex-work"
aops accounts
```

This adds a profile alongside the default login. For Claude Code, use `CLAUDE_CONFIG_DIR`. Only pool accounts authorized for the same work. If two profiles share a login, give them the same `account_key` under that operator in `operators.yaml` so they share a concurrency limit and cooldown.

<details>
<summary>Keep your configuration and manage discovery</summary>

Move the temporary configuration to a new private directory outside the checkout. In future shells, add the checkout's `bin` directory to `PATH` and export `AOPS_HOME` with the new path. The default location is `~/.agent-ops`.

Keep `AOPS_NO_DISCOVER=1` for a manual registry. Automatic discovery can inspect local profiles and update the registry. Preview changes with `aops discover --dry-run` and keep that output private.

</details>

## Run a task

The following examples can use your provider accounts. Start with a read-only lookup.

```sh
printf '%s\n' 'What license is this project released under?' |
  aops run --task-type quick-lookup --prompt-file - --cwd "$PWD" --max-wait 0 --json
```

The [starter routes](examples/routing.yaml) try Codex first for `quick-lookup` and `backend-build`, and Claude Code first for `code-review`. Edit `$AOPS_HOME/routing.yaml` to change the order. Run `aops validate` after edits.

Within an operator, aops prefers the account with the fewest active runs. Ties go to the least recently used login. If a provider reports a quota or authentication failure, aops puts that account in cooldown and tries another eligible account. A worker that replies `CANNOT: <reason>` sends the task to the next eligible operator.

**A route sets the order of preference.** After the listed steps, aops can try other enabled operators with suitable access. Use `--exclude` to rule out an operator. To restrict a run to one login, combine `--operator codex --account work --no-fallback`. Use `--max-wait 0` to skip waiting for capacity.

For write access, use `backend-build` with a task brief in a separate checkout. A failed attempt can leave edits that the next worker will see.

## Review a change

If Codex built the change, give another operator the original requirement and the diff. Run this from the target Git checkout with your requirement saved in `brief.txt`.

```sh
aops review --builder codex --task-file brief.txt --working-tree --cwd "$PWD" --json
```

After fallback, use the final `operator` from the run as the builder. Review excludes that operator and aliases pointing to the same executable. You can also pass `--diff-file`, `--git-range`, or `--artifact` instead of `--working-tree`.

Check **both** `ok` and `verdict`. A completed review can return `ok: true` with `REQUEST_CHANGES`. A missing verdict fails the attempt. Even with `APPROVE`, run the tests that establish correctness. Exit code 4 means no attempt completed successfully.

## Compare costs

```sh
aops usage --days 7 --json
```

Usage groups attempts by operator, routed model, and task type. For a single run, read `attempts` in the JSON response. It includes failed attempts as well as the successful one. `elapsed_s` includes time waiting for capacity.

| Field | Meaning |
| --- | --- |
| `list_cost_usd` | The provider's reported list price for one attempt, when available. |
| `list_cost_reported_attempts` | How many attempts supplied a price. |
| `total_list_cost_usd` | The sum when every attempt has a price. A missing price makes the total `null`. |

A missing price is **unknown**, never zero. List prices can differ from your bill. aops follows your route order without comparing live prices.

Compare **cost per verified result**. Try a cheaper model first for routine lookups, then compare both routes on the same tasks with the same acceptance checks. Include retries and reviews. For example, a $0.02 failed attempt followed by a $0.08 success costs $0.10 before review. A model that gets it right on the first try for $0.07 would cost less.

## Permissions and privacy

Only send work that every eligible provider may receive. Keep credentials in the CLI's login store or use a private `env_file` for an account. Keep your registry, logs, and ledger out of version control.

<details>
<summary>What can each CLI read or change?</summary>

The starter configuration asks Codex for its `read-only` sandbox and limits Claude Code to `Read`, `Glob`, and `Grep` for read tasks. For writes, it requests Codex's `workspace-write` or Claude Code's `acceptEdits` mode. The CLI enforces these controls. A prompt alone cannot restrict file access.

For generic adapters, verify the read restrictions before routing sensitive tasks. Explicit routes and operator pins can launch an adapter without read flags or a guard. The optional macOS `invoke.read_guard: sandbox-exec` blocks writes within the working directory and Git root, subject to `read_guard_allow` exceptions. Other paths remain outside that protection.

aops writes state even for read tasks. `$AOPS_HOME/logs/` contains per-attempt output and metadata. `$AOPS_HOME/ledger.jsonl` contains account labels, working paths, usage, and outcomes. Redaction can miss sensitive text in logs, answers, and `--out` files. Providers can also retain their own records.

</details>

## Use aops from a coding agent

Install the [distribute skill](skills/distribute/SKILL.md) with the Skills CLI.

```sh
npx skills add https://github.com/kapilnchauhan77/aops --skill distribute
```

<details>
<summary>Install the skill manually</summary>

From the checkout root, copy the skill into a new directory. For Claude Code, use `$HOME/.claude/skills/distribute` instead.

```sh
skill_dir="$HOME/.agents/skills/distribute"
mkdir -p "${skill_dir%/*}" &&
  mkdir "$skill_dir" &&
  cp skills/distribute/SKILL.md "$skill_dir/"
```

</details>

Start an agent session with `aops` on `PATH` and the configured `AOPS_HOME` in its environment. Ask it to use the [distribute skill](skills/distribute/SKILL.md) for routing or independent review.

## Contributing

To report a routing problem, include your operating system, operator CLI version, and a minimal example with private data removed. For a new adapter, show its invocation, how it signals failure, and one reproducible run. [Open an issue](https://github.com/kapilnchauhan77/aops/issues).

## License

[MIT](LICENSE)
