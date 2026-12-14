# AOPS verification

The [ledger](ledger.tsv) records the checks for this project. They exercise the CLI, the report parser and the page scripts with disposable projects or synthetic data. None contacts a provider.

Six checks cover 100x setup, software task selection, worker results, checkpoint recovery, named files and stop reminders. The editor tests simulate Claude Code, Codex and Antigravity events.

Six checks cover `aops checkpoint find`. They test saved note indicators, exact matches, access from routed workers, empty workspaces and records cleared or replaced during a lookup. If a record changes during the scan, the replacement test checks that the caller sees no partial results and can retry.

Eight checks cover `aops demo`. They exercise a standalone copy with a simulated quota limit, a missing progress note, a wrong marker and a stalled worker. They distinguish a failed router launch from a bad reply and check that a stalled router releases its active worker. They also check that the caller’s files stay unchanged and that routed workers cannot start the demo.

Six checks cover Claude session prices. They compare repeated follow-ups with fresh requests and a non-Claude checkpoint resume. They check that a failed or timed-out follow-up keeps its outcome without acquiring a price. Historical rows with a session marker remain in the ledger and count toward time spent. The checks also cover zero prices and missing receipts.

Six checks cover timeouts with partial output. They check that only the affected attempt carries a warning, even after a fallback succeeds. They also check silent timeouts, saved history, partial review text and retry limits.

Six checks cover Claude Code quota resets. They test which JSON errors count, how aops reads local times and when it keeps the configured wait. Two profiles that share a login must wait together while a second login handles the review. A fresh health check can restore access.

Seven checks cover expired Claude Code logins. They test the exact error, a working sibling profile, overlapping quota limits and a fresh sign-in. They also check that a late response cannot clear a newer failure and that a replacement profile can reuse the old name.

Eight checks cover reviews of uncommitted work. They change individual files, staged entries and the current commit while a mock reviewer waits. They check that aops discards stale replies, leaves earlier output intact, and accepts a stable review. They also cover ignored files, unsupported entries, the Git index and edits during a wait for another reviewer.

Nine checks cover local reports. They compare one export with the failure summary and nine separate retry calculations. They check the file size, labels, missing receipts, conflicting options, and read errors. The browser checks use Node.js with a simulated DOM and clipboard. They cover switching reports, preserving a selection after a bad import, and restoring the sample.

Ten checks cover automatic software review, caller-defined formats and compatibility with the original severity scale. They exercise the three operator routes, severity ranking, conflicting verdicts, opt-outs, the repair limit and the 100x check after a repair. The [review tests](../tests/test_auto_review.py) also cover credential files, changed inputs, aliases and resumed builds. The providers are local fixtures.

The Kapil UI checks exercise scoped memory and operator prompts. The optional toolkit checks use local inputs, a public query validation failure and a browser running in a test environment. They require the prepared dependencies below. The release predicate check enumerates every combination of its six Boolean inputs. The model workflow checks use the pinned 100x example with a seeded defect and simulated operators. The model covers one order with a total of three units.

Six checks cover token counts in the task breakdown. They distinguish a missing count from a reported zero, check input and output separately and preserve numeric subtotals in existing JSON. They also exercise filters, newly appended attempts and conflicting flags.

Six checks cover `aops usage --cache-reads`. Simulated Codex and Claude runs write to a temporary ledger. The tests remove the logs, read the ledger through the CLI and check the weighted share. They also cover resumed sessions, failed runs, invalid receipts, missing counts and zero input.

The [history](history.tsv) records each run. Entries marked `no-commit` came from an export without Git history. The [failure records](red/) show the first assertion each test caught. The [mutation reports](mutation/) list the [seeded defects](edits/) that ran.

## Run the checks

Use Python 3.10+ and a recent Node.js with the built-in test runner. Install 100x with `aops tools 100x setup`. Set `AOPS_TEST_100X_CHECKOUT` to an absolute path to a local Git clone of [100x Engineer](https://github.com/DeadInternetStudios/100x-engineer-skill/tree/89e387a65fa761db1b628a713d07af676313531a) containing revision `89e387a65fa761db1b628a713d07af676313531a`. Tests that exercise setup fetch the pinned revision from that clone. Inspect the ledger commands before running them from the AOPS repository root.

```sh
export AOPS_TEST_100X_CHECKOUT=/absolute/path/to/100x-engineer-skill
export AOPS_TEST_TOOLKIT_HOME="${AOPS_HOME:-$HOME/.agent-ops}"
# Prepare dependencies once with aops tools setup and check aops tools doctor.
aops tools verify run
aops tools verify status
aops tools 100x proof bin/aops
```

Run the matching edits in a disposable checkout to reproduce the failures. The [paired edits](edits/paired/) cover the 100x integration and checkpoint lookup.

```sh
aops tools verify mutate demo-complete --edits verify/edits/demo-complete.json --min 100 --timeout 120
aops tools verify mutate find-replace --edits verify/edits/paired/find-replace.json --min 100 --timeout 120
aops tools verify mutate checkpoint-resume --edits verify/edits/paired/checkpoint-resume.json --min 100 --timeout 120
```
