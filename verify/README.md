# AOPS verification

These six sampled checks cover the 100x integration in `bin/aops`. Each runs a real CLI with disposable projects and simulated provider commands. The tests never contact an account. They cover setup state, software task selection, worker results, checkpoint recovery, named files and stop reminders. Direct editor tests use simulated Claude Code, Codex and Antigravity events.

The [ledger](ledger.tsv) records each claim and the files it covers. The [history](history.tsv) came from an isolated export of the staged files. It records `no-commit` because the export had no Git history. The [failure records](red/) and [mutation reports](mutation/) show which assertions caught each [seeded defect](edits/).

## Run the checks

Install 100x with `aops tools 100x setup`. Set `AOPS_TEST_100X_CHECKOUT` to an absolute path to a local Git clone of [100x Engineer](https://github.com/DeadInternetStudios/100x-engineer-skill/tree/89e387a65fa761db1b628a713d07af676313531a) containing revision `89e387a65fa761db1b628a713d07af676313531a`. Tests that exercise setup fetch the pinned revision from that clone. Inspect the ledger commands before running them from the AOPS repository root.

```sh
export AOPS_TEST_100X_CHECKOUT=/absolute/path/to/100x-engineer-skill
aops tools verify run
aops tools verify status
aops tools 100x proof bin/aops
```

To reproduce a seeded failure, run the matching edit in a disposable checkout.

```sh
aops tools verify mutate checkpoint-resume --edits verify/edits/checkpoint-resume.json --min 100 --timeout 120
```
