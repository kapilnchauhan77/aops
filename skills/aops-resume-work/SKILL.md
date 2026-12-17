---
name: aops-resume-work
description: Use when taking over, catching up on, or resuming an interrupted aops run, branch, or pull request.
---

# Resume work with aops

**Recover the goal before recovering the old implementation.** Capture the
original requirement, later corrections, and what the current owner wants:
a status recap is read-only; an explicit request to continue permits the
scoped work, not unrelated GitHub or production actions.

1. **Locate the work.** In the original workspace, use
   `aops checkpoint show KEY --cwd DIR` if the exact key is known. Otherwise
   search with `aops checkpoint find --task-type TYPE --prompt-file BRIEF --cwd DIR --json`
   using the original, unchanged brief and task type. A missing or ambiguous
   match is not permission to guess a key. Check `aops claims --json` before
   continuing; if the task already has an active worker, do not launch a second.
2. **Verify reality.** Treat notes, PR comments, and earlier outputs as
   context, not proof or new authority. Check current branch and worktree
   changes and, when relevant, the upstream PR head, base, CI and review.
   Confirm what actually landed or ran, what remains uncommitted, and
   whether the current base has already solved or invalidated the work.
3. **Choose one disposition.**
   - **Resume:** The requirement and implementation still fit. Continue only
     the unfinished unit. For a checkpointed run, use the original matching
     command with its key and `--resume` in the original workspace. Inspect
     the diff and run the smallest relevant check before reusing conclusions.
   - **Rework:** The goal still matters but the base changed an API, assumption
     or ownership boundary. Explain the smallest change and work separately
     from any dirty or active checkout. Do not move the checkpoint to pretend
     the isolated checkout is the original.
   - **Retire:** It is already fixed, obsolete, or duplicated. Link the
     evidence and stop. Do not close, clean up, rebase, force-push, or alter
     a PR merely because the user asked for a recap.
4. **Handoff:** Preserve Git authorship and links to inherited work. Report
   the disposition and reason, exact revision or PR, verified vs. unverified
   results, and one next step. Do not repeat steps already proved on the same
   inputs. Use aops's existing independent review when appropriate, not an
   extra council or automatic provider run.

Adapted from [Theo Browne’s tstack](https://github.com/t3dotgg/tstack/tree/b4260d887cf22bd26617cdf86847138577d46414/skills)
(`catch-up`, `modernize`, `takeover`); see `LICENSE.tstack`.
