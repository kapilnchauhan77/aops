# The reviewer was right about the wrong files

[aops](https://github.com/kapilnchauhan77/aops) maintainer report · 13 December 2026 (IST)

Claude Code rejected this sentence in a directory listing for aops.

> A free browser editor lets you prepare a handoff without signing in.

The reviewer could see a page that played recorded handoffs. It found no text fields and no way to save a note. That was accurate for the files it had. The [editor](https://kapilnchauhan77.github.io/aops/handoff.html) was already live. [GitHub Pages had deployed the editor](https://github.com/kapilnchauhan77/aops/actions/runs/49011694228) before the review.

Codex had sent the proposed listing through `aops review` with `--cwd` pointing to an old test directory. Its web files matched [v0.3.2](https://github.com/kapilnchauhan77/aops/tree/v0.3.2/docs). The [next commit](https://github.com/kapilnchauhan77/aops/commit/7f1af0092c786ea06f415b2263a458ffd722c626) added the editor. For the second review, Codex used an export of that commit and updated the brief to name the revision and the files to inspect. Claude Code approved the listing.

## What the two reviews cost

Both runs used the same configured Claude Code account and model, `claude-opus-5-5`. Each made one attempt. These are the fields from the two aops results.

| Files reviewed | `ok` | `verdict` | `elapsed_s` | `total_list_cost_usd` |
| --- | --- | --- | ---: | ---: |
| Old test directory | true | REQUEST_CHANGES | 36.066 | 0.7686058 |
| Export of `7f1af00` | true | APPROVE | 31.217 | 0.7487778 |

The two reviews took **67.283 seconds** combined and reported **$1.52** in list prices, rounded after adding the two amounts. That excludes drafting, diagnosis and the time between runs. Actual billing is unknown. The brief changed along with the files, so this pair cannot isolate the effect of the file change or establish typical savings.

Both runs returned `ok: true`. That means a reviewer returned a usable verdict. A release check that looked only at `ok` would have missed the rejection.

## Check the evidence before paying for another review

You can [compare the two revisions on GitHub on GitHub](https://github.com/kapilnchauhan77/aops/compare/v0.3.2...7f1af0092c786ea06f415b2263a458ffd722c626) without cloning the repo. Look for `docs/handoff.html`, the editor page added after v0.3.2.

Run this from a clone of aops with the tag and commit available. It uses Git locally and makes no model calls.

```sh
git diff --name-status v0.3.2 7f1af00 -- docs/
git grep -n -e '<textarea' -e 'link.download' 7f1af00 -- docs/handoff.html docs/handoff.js
```

The diff shows three new editor files and a change to the original page. The second command finds the text fields and the download code. To check the user experience, [open the editor](https://kapilnchauhan77.github.io/aops/handoff.html), change the next step and download the note.

For a review of a published feature, identify the deployed revision first. Compare the files in the reviewer's actual directory with that revision. In this case a single file check would have caught the mistake, even in an export without a `.git` directory.

```sh
# Run from the aops clone. Set REVIEW_DIR to the directory intended for --cwd.
(
  set -eu
  : "${REVIEW_DIR:?Set REVIEW_DIR to the review checkout}"
  expected=$(git rev-parse --verify 7f1af00:docs/handoff.html)
  actual=$(git hash-object --no-filters -- "$REVIEW_DIR/docs/handoff.html")
  test "$expected" = "$actual"
)
```

A missing or different file gives a nonzero exit status. A match covers only that file. For the next review, pass the checked directory to [`aops review --cwd`](../README.md#review-a-change) and inspect both `ok` and `verdict`.

If you found this check useful, [star aops](https://github.com/kapilnchauhan77/aops) to find the review workflow again.
