"""Delete the branches gh-action-mutex keeps its locks on, once no job is using them.

The action creates a branch for each lock and never deletes it. A branch is stale when its queue is empty, or when the
job holding the lock died without giving it up, which would make every later job wait for it in vain. Deleting a branch
that is in use would let two jobs hold the lock at once. The action creates a deleted branch again when it needs it.
"""

import subprocess
import sys
import time

REMOTE = "origin"
QUEUE_FILE = "mutex_queue"
SECONDS_PER_DAY = 24 * 60 * 60


def run_git(*args: str, check: bool = True) -> str:
    return subprocess.run(  # noqa: S603 # git with this script's own arguments
        ["git", *args],  # noqa: S607 # whichever git is on PATH
        check=check,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout


def fetch_mutex_branches() -> dict[str, str]:
    """Return the newest commit of each mutex branch on the remote, by the branch's name."""
    # git fetch --depth fails, without an error message, when no branch on the remote matches
    if run_git("ls-remote", REMOTE, "refs/heads/mutex-*") == "":
        return {}
    _ = run_git("fetch", "--depth", "1", REMOTE, f"+refs/heads/mutex-*:refs/remotes/{REMOTE}/mutex-*")
    listing = run_git("for-each-ref", "--format=%(refname:lstrip=3) %(objectname)", f"refs/remotes/{REMOTE}/mutex-*")
    return dict(line.split(" ") for line in listing.splitlines())


def is_stale(*, commit: str) -> bool:
    if run_git("ls-tree", "--name-only", commit, QUEUE_FILE) == "":
        return False  # a branch of code that happens to be named mutex-something
    queue = run_git("show", f"{commit}:{QUEUE_FILE}")
    if queue == "":
        return True
    # each line is a job's ticket, <run id>-<when it asked for the lock, in Unix seconds>-<random number>-<suffix>, and
    # the first line's job holds the lock
    lock_requested_at = int(queue.split("-")[1])
    # a job on a GitHub-hosted runner is stopped after 6 hours, so one this old died without giving up the lock
    return time.time() - lock_requested_at > SECONDS_PER_DAY


def try_to_delete(*, branch: str, commit: str) -> str:
    # the lease makes the remote refuse if a job has asked for the lock since the queue was read from `commit`
    lease = f"--force-with-lease=refs/heads/{branch}:{commit}"
    return run_git("push", "--porcelain", lease, REMOTE, f":refs/heads/{branch}", check=False)


def main() -> None:
    refused: list[str] = []
    for branch, commit in fetch_mutex_branches().items():
        if not is_stale(commit=commit):
            continue
        report = try_to_delete(branch=branch, commit=commit)
        if "(stale info)" in report:
            print(f"Kept {branch}: a job has just asked for its lock")  # noqa: T201 # what it did goes in the workflow run's log
        elif "[deleted]" in report:
            print(f"Deleted {branch}")  # noqa: T201 # what it did goes in the workflow run's log
        else:
            refused.append(branch)
    if refused:
        sys.exit(f"Could not delete, see git's errors above: {', '.join(refused)}")


if __name__ == "__main__":
    main()
