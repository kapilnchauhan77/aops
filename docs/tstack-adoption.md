# What aops adopts from tstack

Reviewed [Theo Browne's tstack at b4260d8](https://github.com/t3dotgg/tstack/tree/b4260d887cf22bd26617cdf86847138577d46414)
(MIT) against aops's checkpoint, review and release workflows. The adaptations
are opt-in instructions for the caller, not part of every routed prompt.

| tstack skill | aops disposition |
| --- | --- |
| `takeover` | Adapted: verify prior work and preserve authorship before continuing. |
| `catch-up` | Adapted: choose resume, rework or retire; a recap never authorizes cleanup. |
| `modernize` | Adapted: check whether the goal and design still fit the current base before touching the branch. |
| `babysit-pr` | Adapted: one supported watch per PR, deduplicated, on the current head; no imported polling script. |
| `file-pr` | Adapted: a scoped diff and a useful verification summary, not automatic posting or attribution claims. |
| `full-stop` | Adapted the readiness handoff only, not queue, draft or auto-merge mutations. |
| `sol-loop` | Not imported: aops already has bounded, independent review and targeted repairs. |
| `council` | Not imported: multiple flagship-model rounds would duplicate review and add usage. |
| `full-send` | Not imported: merge/release authorization stays separate from the workflow. |
| `leaving-pr-comments` | Not imported: posting is separately authorized and repo conventions vary. |

See [aops-resume-work](../skills/aops-resume-work/SKILL.md) and
[aops-pr-followthrough](../skills/aops-pr-followthrough/SKILL.md). Each bundle
includes Theo's MIT notice; no upstream scripts or hooks are distributed.
