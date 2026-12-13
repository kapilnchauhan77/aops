# AOPS verification

The [ledger](ledger.tsv) tracks 12 sampled checks. Each runs the CLI in a disposable project with simulated workers. None contacts a provider.

Six checks cover 100x setup, software task selection, worker results, checkpoint recovery, named files and stop reminders. The editor tests simulate Claude Code, Codex and Antigravity events.

Six checks cover `aops checkpoint find`. They test saved note indicators, exact matches, access from routed workers, empty workspaces and records cleared or replaced during a lookup. If a record changes during the scan, the replacement test checks that the caller sees no partial results and can retry.

The [history](history.tsv) records each run. Entries marked `no-commit` came from an export without Git history. The [failure records](red/) show the first assertion each test caught. The [mutation reports](mutation/) list the [seeded defects](edits/) that ran.

## Run the checks

Install 100x with `aops tools 100x setup`. Set `AOPS_TEST_100X_CHECKOUT` to an absolute path to a local Git clone of [100x Engineer](https://github.com/DeadInternetStudios/100x-engineer-skill/tree/89e387a65fa761db1b628a713d07af676313531a) containing revision `89e387a65fa761db1b628a713d07af676313531a`. Tests that exercise setup fetch the pinned revision from that clone. Inspect the ledger commands before running them from the AOPS repository root.

```sh
export AOPS_TEST_100X_CHECKOUT=/absolute/path/to/100x-engineer-skill
aops tools verify run
aops tools verify status
aops tools 100x proof bin/aops
```

To reproduce a lookup failure, run the matching edit in a disposable checkout. The [paired edits](edits/paired/) reproduce the integration checks after the lookup change.

```sh
aops tools verify mutate find-replace --edits verify/edits/find-replace.json --min 100 --timeout 120
aops tools verify mutate checkpoint-resume --edits verify/edits/paired/checkpoint-resume.json --min 100 --timeout 120
```
