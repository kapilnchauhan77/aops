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

## Timing and proof scope

On 20 December 2026 we used a historical [AOPS release](https://github.com/kapilnchauhan77/aops/commit/1dfae52af085e9330f40232af9e51fe6d434ce1d) to test Prashanth review on Apple silicon. The six planted defects broke mail extraction, review recovery, the release decision, plugin version consistency, the npm lock and UI skill packaging. Times are elapsed CLI seconds for individual runs. Prices are summed provider list prices in USD. They exclude local compute. Subscription charges were unavailable.

| Review input | Claude Opus 5.5 calls | Seconds | Reported USD | Result |
| --- | ---: | ---: | ---: | --- |
| 84 files, two parts, low effort | 2 | 57.07 | 2.627 | Deadline, no verdict |
| Same 84 files, four parts, low effort | 4 | 38.88 | 2.915 | Requested changes, 6 of 6 planted defects, 8 additional findings unclassified |
| Five files changed from the unaltered release, default effort | 1 | 26.07 | 0.182 | Reviewer found all 6. All 6 selected local checks failed in 1.49 seconds, so AOPS returned `checks_failed` with no approval. |

All six local commands passed against the unaltered snapshot. The two large runs used the same 583,005-byte review input and a 55-second budget. The smaller run used a known baseline, different context and a separate check plan. These samples cannot establish typical latency, precision or a cost advantage on other work. More parallel calls can cost more.

In a separate installed-package test, the reviewer found a conversion failure in a sample function for integers over Python's decimal digit limit. After the fix, the first review approved in 18.76 seconds. Repeating the same brief, key and revision took 1.25 seconds and made zero model calls. A later commit broke the handling of zero. The reviewer and a pinned check caught it in 14.99 seconds.

An earlier attempt under heavy CPU load took 63.78 seconds and returned no verdict. That exposed redundant Git scans after timeout. A regression test checks that the router stops launching them once time runs out. Host stalls can still delay process cleanup. A timeout is always an incomplete review.

### Four-second review target

On 20 December 2026 we timed each command from launch to exit on an Apple M4 Mac. The first two rows used the same five-file Git diff and the same six pinned commands. We checked both hashes. All six commands passed on the original code and failed on the changed code.

| Input and mode | Wall time | Model calls | Reported USD | Outcome |
| --- | ---: | ---: | ---: | --- |
| Five files, v0.16.0, checks alongside Claude Opus 5.5 | 26.066 s | 1 | 0.1817 | Six failures and six model findings. Approval blocked. |
| Same files, `--quick`, checks first | 1.738 s | 0 | 0 | Six failures. Approval blocked before dispatch. |
| Corrected integer label, normal budget, Antigravity | 12.163 s | 1 | Unknown | Approved |
| Same brief, task key, plan and commit, `--quick` | 0.357 s | 0 | 0 | No change and no new verdict |
| New commit that treats zero as missing, `--quick` | 0.541 s | 0 | 0 | Pinned check failed |
| Corrected label in a fresh checkout, `--quick`, Antigravity | 3.814 s | 1 | Unknown | Check passed. Reviewer timed out. No verdict. |

The five-file case returned a rejection about 15 times sooner. It produced no model analysis in quick mode. The label trials used `gemini-4-hydrogen-low`. That provider did not report prices. Zero calls means zero model cost. These figures exclude local compute and do not measure account charges.

A four-second target cannot guarantee a verdict. An earlier build took 7.38 seconds under memory pressure. A separate local Qwen3.5 4B experiment with a warm instruction cache approved a correct two-line example in 3.46 seconds. It also approved an incorrect quantity check in 2.18 seconds. The code allowed zero despite a positive-only requirement. We did not enable that reviewer.

To repeat the workflow, use a clean checkout and the [pinned check plan](../README.md#run-tests-and-proof-checks). Start with a named approval. Repeat with `--quick`, then commit a failing case on the same branch. Compare the exit status, `outcome`, `checks`, `attempts` and `verdict` in the JSON. Include process startup in wall time. The [CLI tests](../tests/test_quick_review.py) use real Git and simulated reviewers to exercise retries, changed inputs, missed paths, shorter deadlines and final reviews.

### Matched Prashanth review

On 20 December 2026 we ran the same three requests against [the previous CLI](https://github.com/kapilnchauhan77/aops/commit/578d27da608ed4481c4549457204903a6e788bf0) and the new review path on one Mac. Each used Antigravity with `gemini-4-hydrogen-low`, the same brief and Git range, and the same sequence of commits. We timed each command from launch to exit.

| Request | Previous | Current | Observed result |
| --- | ---: | ---: | --- |
| Review a corrected integer label | 29.915 s | 23.178 s | Both approved |
| Repeat with no edits | 21.772 s | 2.374 s | AOPS skipped the new call and issued no new verdict |
| Introduce a regression for zero | 19.956 s | 14.039 s | Both identified the wrong result and requested changes |
| **Total** | **71.643 s** | **39.591 s** | **Three model calls fell to two** |

The sequence took 44.7% less time in this trial. It was one small example per version. Provider latency varies, and these calls had no reported dollar prices. The larger trial above used a different model and input.

### Track Python functions

If two rules cover the same Python file, an edit to one function can leave the other rule valid. Start with a green, synced ledger and a machine-generated failing witness for each rule. Create a JSON map such as `roots.json` with existing rule IDs and their real entry points.

```json
{
  "retail": {"prices.py": ["retail"]},
  "partner": {"prices.py": ["partner"]}
}
```

```sh
aops tools verify scope --file roots.json
aops tools verify plan
```

Commit [the generated map](impact.json) with the ledger. Each rule can narrow one covered Python file. Other covered files, including tests, still count in full. Include every entry point and indirect dependency that the test uses. The adapter reads Python source without importing it. It follows references to local helpers and constants, including recursive calls. It tracks class bodies, signatures, decorators, imports and module initialization conservatively.

AOPS names `build_parser` as its argparse dispatcher in this map. The dispatcher still counts as shared code. The declared roots select the relevant callbacks registered through `set_defaults(fn=...)`. Only use this option when each test's callbacks are known. Leave dynamic code or uncertain coverage at whole-file scope. Static analysis cannot discover every runtime dependency.

A scoped match requires the previous green run, an intact failing witness and unchanged rule data. Missing or invalid scope evidence falls back to whole-file checks. `verify status` labels matches as `reused`. The `proof` JSON lists their IDs. The upstream 100x CLI and AOPS release acceptance still compare whole files. Use `aops tools verify run ID` to refresh a reused rule for a release, then review and sync it. A bare run never grants release approval.

In the [two-rule CLI fixture](../tests/test_ledger_delta.py), the previous command ran both checks every time. The new command ran zero for an unchanged repeat, one for a retail-only edit and both after a shared change. Median run and sync times across three paired trials were 0.62 to 0.49 seconds, 1.75 to 1.46 seconds and 1.92 to 1.55 seconds respectively. These timings exclude installation and initial scope binding.

### Replay the decision check

[The CLI](../bin/aops) calls `review_disposition` with the candidate verdict and four observations. [The test](../tests/test_fast_review.py) calls that function for all 48 combinations and compares the results to the [Lean table](lean/ReviewGate.lean). Run both from the project root.

```sh
(cd tests && python3 -B -m unittest test_fast_review.FastReview.test_gate_exhaustive)
lean -j2 verify/lean/ReviewGate.lean
```

`approval_iff` proves that the table approves exactly a current, on-time, complete approval with passing checks. `preserve_request` proves the corresponding rule for a request for changes. Lean 4.37.1 reported no axioms for either theorem. The table assumes correct input snapshots, clock readings, completion flags and check results. It cannot establish that a particular reviewer found every bug. The Python test binds the table to these inputs. It does not verify the Python interpreter, other code paths or processes.

On an external drive, the original file with the default Lean imports timed out once. With a longer allowance it took 259.72 seconds. Importing only `Init.Core` and `Init.Tactics` took 22.82 seconds in the first measured run. A warm `aops check` with Lean, the Python comparison and native `cmp` finished in 2.49 seconds. An admitted example caused the runner to reject the file even though Lean exited 0. This exercise used real processes. The [Rattle tests](../tests/test_fast_checks.py) use a Bazel fixture to check arguments, blocked targets and failures. The Linux compiler was unavailable on this Mac.

## Run the checks

Use Python 3.10+ and a recent Node.js with the built-in test runner. Install 100x with `aops tools 100x setup`. Set `AOPS_TEST_100X_CHECKOUT` to an absolute path to a local Git clone of [100x Engineer](https://github.com/DeadInternetStudios/100x-engineer-skill/tree/89e387a65fa761db1b628a713d07af676313531a) containing revision `89e387a65fa761db1b628a713d07af676313531a`. Tests that exercise setup fetch the pinned revision from that clone. Inspect the ledger commands before running them from the AOPS repository root.

```sh
export AOPS_TEST_100X_CHECKOUT=/absolute/path/to/100x-engineer-skill
export AOPS_TEST_TOOLKIT_HOME="${AOPS_HOME:-$HOME/.agent-ops}"
# Prepare dependencies once with aops tools setup and check aops tools doctor.
aops tools verify plan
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
