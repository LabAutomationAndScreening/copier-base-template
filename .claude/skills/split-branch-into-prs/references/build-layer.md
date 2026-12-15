# Build a layer

Read this when the user has explicitly authorized building a specific layer of a planned split. Re-read their
commit rules before every layer: "looks good" and "do layer N" authorize building and verifying, not
committing, pushing or opening a PR. `main` stands for the branch the split lands on.

## 1. Load the layer

`bd show <child> --json` gives the branch name, the base, the carve instructions, the interim spots and the
talking points. An independent layer is buildable from the start, and `bd ready` lists it. A stacked layer is
buildable as soon as its parent's notes record a pushed branch and an open PR, because the child is cut from
the parent's tip and reviewed against it; `bd ready` lists it only once the parent closes, which is after the
parent merges, so do not wait for that. A layer with several parents waits until at most one of them is
unmerged, then stacks on that one, once it holds what the others brought to `main`: `git fetch origin`, then
`git merge-base --is-ancestor origin/main origin/<parent-branch>`. A parent built beside them fails that check
until it is brought up to date the way
`.claude/skills/split-branch-into-prs/references/after-merge.md` does for an independent sibling, which is a
merge, its checks and a plain push on that layer, so it needs the same go-ahead as any of its commits.

## 2. Create the branch

```bash
git fetch origin
git switch -c <layer-branch> origin/main              # independent layer
git switch -c <layer-branch> origin/<parent-branch>   # stacked layer, from the parent's current tip
```

A stacked layer whose parents have all merged by the time it is built is built as an independent one: from
`origin/main`, with `main` as its PR's base and the independent wording in its PR body. Its parents' squashes
are already in `main`, and their branches are gone, or survive only as stale `origin/<parent-branch>` refs,
since `git fetch` without `--prune` keeps them.

Use the name the plan recorded. A name nested under the big branch's (`<big-branch>/<slug>`) cannot exist
while `<big-branch>` does, so plans use `<big-branch>--<slug>` or a plain slug.

## 3. Build it

- Take whole files from the big branch with `git restore --source=<big-branch> -- <paths>`.
- Carve shared files by hand toward the final file's ordering, so a later layer only inserts or edits code and
  never moves any.
- Write the interim forms the plan names, and leave the comments that name the layer completing them.
- Run the layer's regeneration steps, and read the generated diff for rewrites of unrelated files.
- Mark the files the layer adds with `git add --intent-to-add <paths>`. `git restore` writes only the working
  tree, so a file the base lacks is otherwise untracked and missing from the diff below; `git status --short`
  should then list no `??` file that belongs in the layer.
- Then `git diff <base-of-this-layer>` (`origin/main` or the parent branch) and account for every hunk. A hunk
  that belongs to another layer rode in with a whole-file restore: a sibling's unmerged change has to be
  trimmed out, while a change the big branch picked up from an already merged or parent layer's review is
  correct and stays.
- Stop at the edge of the carve. A missing guard, a better name, a bug you notice: note it on the layer's
  child and raise it with the user. If they want it, it goes through `/create-issues` and the user's `/red`,
  `/green` and `/refactor`, not into this build.

## 4. Verify

- Lint and type checks the way CI runs them, for example `pre-commit run -a`.
- The full unit suite with coverage.
- E2E against a fresh build for every flow the layer touches; a stale build reports false greens.

A hook that checks for a dirty tree fails when run by hand on uncommitted work. Check whether it skips itself
inside a real commit before chasing it.

## 5. Commit, when authorized

Plain, small commits are enough: the squash merge erases them, and reviewers link to them mid-review, so
there is nothing to gain from curating them and something to lose from rewriting them. After the last commit,
`git status --porcelain` is empty, so the tip is the tree you verified.

## 6. Push, when authorized

`git push -u origin <layer-branch>`. Never with force, here or later.

## 7. Open the PR, when authorized

Write the body from the repository's PR template. Its reviewer-notes section, the one that asks about merge
order, says how this PR relates to the split, since the plan itself is invisible to reviewers:

- Independent: "Part of splitting #<big-pr> (`<big-branch>`) into reviewable pieces; independent of the other
  parts."
- Stacked: "Part of splitting #<big-pr>. Stacked on #<parent-pr> (`<parent-branch>`): this PR's base is that
  branch, so the diff shows only this layer. It stays a draft until #<parent-pr> merges and GitHub retargets
  it to `main`; then it is brought up to date by merging and marked ready."

```bash
gh pr create --base <main or parent-branch> --head <layer-branch> --title '<title>' --body-file <body.md> [--draft]
```

A stacked PR is always a draft: the merge button on a PR whose base is a layer branch merges into that branch,
skipping `main`'s protections and merge queue, and a draft cannot be merged. An independent PR opens as the user
chose. If you may not open PRs yourself, hand the user the command.

If the AI reviewer skips drafts or non-default bases (checked in the plan's Step 1), trigger a review by hand,
for CodeRabbit with a `@coderabbitai review` comment, or tell the user none will come until the retarget.

Once a review is on its way, wait for it with `task wait-for-ai-review PR=<n>` as a background command, never with a
polling loop of your own, and carry on with the steps below. Its output is one line of JSON, and `task --list` says
what its exit code means. A `check_completed` whose check run (`completed_at` in `reviewers`) finished before you asked
for the review is about the earlier skip, and the task gives the same answer until the new review's check run replaces
that one. So wait a minute (a background `sleep 60`) before running it again, and after the third such answer tell the
user the review hasn't started. When it lists open threads (`open_threads`), or a reply in a resolved thread raises
something new, tell the user, and offer to go through them with `/address-pr-comments`. `to_read` lists the resolved
threads to check, which the verdict doesn't count, but only the newest reply of each: read the whole thread
(pr-comments' Read with `--thread <thread_id>`) and every reply after the user's last one. A `flagged` whose `check_run`
in `reviewers` is null means the review you asked for hasn't started: tell the user that too, and run the task again
once the threads are handled. If there is still no check run then, or the verdict is `no_review_of_head` (no check run,
and nothing open to handle first), tell the user the review hasn't started and stop waiting.

## 8. Point out the interim spots

Start one review thread per spot with the **pr-comments** skill's Post, so the attribution conventions hold:
`post.py --pr <n> --path <file> --line <line> --body-file <file>`, one body file per spot. Draft them all, then get
every draft approved in one question that shows each one's text, path and line. `post.py` anchors each thread to the
PR's head and refuses a line outside the diff's hunks; give a spot that can't take a line comment a file-level
thread (no `--line`). Not through post-review-findings: its marker turns each note into an AI review finding, which
`/address-pr-comments` then waits for a reply to and has verified.

## 9. Fold the layer back into the big branch

This gives the big branch an ancestry that includes the layer. Later review fixes then flow into it by merge,
the big PR can show only the remaining work when it is kept as the final layer, and the shortcut in
`.claude/skills/split-branch-into-prs/references/after-merge.md` becomes safe. The merge is a commit on the
big branch, so it needs the same go-ahead as any other commit.

```bash
git switch <big-branch>
git merge origin/main           # first, so that the layer's merge below adds nothing but ancestry; resolve any conflict by hand
BEFORE=$(git rev-parse HEAD)
git merge --no-ff --no-commit <layer-branch>   # stops before committing even when clean; resolve any conflict by hand, as below
git diff "$BEFORE"              # the merge in the working tree: empty unless the layer holds something the big branch does not
```

Resolve the second merge by hand, never with `-X ours`. A conflict at an interim form takes the big branch's
version. A conflict anywhere else is a change only the layer has, such as a regeneration or lint fix on a line
the big branch also changed: `-X ours` would drop it without a trace, and the merge would record the layer as
an ancestor, so no later merge could bring it back. Each change only the layer has, conflicted or not, shows in
the diff. An interim form that merged without a conflict, such as a stub where the big branch still has the
base's text, shows there too: like a conflicted one, it takes the big branch's version, so put `$BEFORE`'s lines
back. For every other change, either the carve is wrong, so fix the layer, or the change is wanted, so keep it
and record it as a deviation on the layer's child. Stage every resolved or restored file with `git add`: the commit
takes the index, not the working tree, so a restore left unstaged would commit the interim form while
`git diff "$BEFORE"` looks right. Once `git diff --cached "$BEFORE"` shows only the kept changes and `git diff`
shows nothing left unstaged, commit the merge with `git commit --no-edit`. Push the big branch with a plain push;
this is part of pushing the layer.

When the big PR is kept as the final layer and the unmerged layers form one chain, retarget it to the top of
that chain with `gh pr edit <big-pr> --base <top-layer-branch>` and mark it a draft while its base is a layer
branch. Its Files Changed tab then shows only the remaining work. With several independent layers still open,
leave its base on `main`; it shows all of them until they merge.

## 10. Record

```bash
bd update <child> --status in_progress --append-notes "branch <layer-branch>, base <base>, PR #<n>, head <sha>, review <id>" --json
```

## 11. While the layer is in review

- **Review fixes** are new work unless purely mechanical (a typo, a lint fix, a rename): each goes through
  `/create-issues`, then the user's `/red`, `/green` and `/refactor`, and lands as commits on the layer branch,
  pushed plainly. After each, merge the layer branch into the big branch again. Now a conflict can be real: a fix touching a line a later layer also edits is merged by
  hand, applying the fix into the big branch's version. `git diff <before> HEAD` on the big branch must show
  only the fixes.
- **Stacked children** merge the parent branch (`git merge <parent-branch>`) so that each stays merged up to
  its parent's tip. `.claude/skills/split-branch-into-prs/references/after-merge.md` checks
  `git merge-base --is-ancestor <parent-tip> <child>` before it takes any shortcut, and a child that lags turns
  the parent's fixes into conflicts resolved the wrong way.

## Pitfalls

- **Agreement is not authorization.** The user calling a reviewer's suggestion or your idea good does not
  start the work; `/create-issues` and the user's `/red`, `/green` and `/refactor` do.
- **The merge button on a stacked PR merges into the parent branch.** Drafts cannot be merged, which is why
  stacked PRs stay drafts until GitHub retargets them to `main`.
- **CI may not run for PRs whose base is a layer branch**, when the workflow filters `pull_request` by branch.
  The plan's Step 1 checks; if filtered, the layer's checks run locally and the PR says so.
- **The AI reviewer may skip drafts or non-default bases.** Trigger by hand or warn the user.
- **A nested branch name fails to create** while the big branch exists, with "cannot lock ref".
- **Whole-file restores carry every layer's changes to that file.** The diff review in step 3 is where
  siblings' unmerged changes get trimmed out.
- **Hooks that only fail on manual runs** and **generators that rewrite unrelated files** cost time when
  mistaken for real failures. Read the hook, read the generated diff.
- **E2E against a stale build reports false greens.** Rebuild before every E2E run.
