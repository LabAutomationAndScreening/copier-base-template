"""Delete the branches gh-action-mutex keeps its locks on, once no job is using them.

The action creates a branch for each lock and never deletes it. A branch is stale when its queue is empty, or when every
job in the queue died without removing its ticket, which would make later jobs wait for the lock in vain. Deleting a
branch while a job holds the lock, or waits for it, could let two jobs hold it at once: a waiting job that finds the
queue empty goes ahead without a ticket, so the next job doesn't know to wait for it. The action creates a deleted
branch again when it needs it.
"""

import re
import subprocess
import sys
import time

REMOTE = "origin"
QUEUE_FILE = "mutex_queue"
# the line a job adds to the queue: <run id>-<when it asked for the lock, in Unix seconds>-<random number>, and since
# v1.0.0-alpha.10 of the action -<suffix>
TICKET = re.compile(r"\d+-(\d{10})-\d+(-.*)?")
SECONDS_PER_DAY = 24 * 60 * 60


class CleanupError(Exception):
    pass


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
    listing = run_git("for-each-ref", "--format=%(refname:lstrip=3) %(objectname)", f"refs/remotes/{REMOTE}")
    # filtered here because in a for-each-ref pattern, * would leave out names with a slash, such as a Docker image's lock
    return dict(line.split(" ") for line in listing.splitlines() if line.startswith("mutex-"))


def holds_a_lock_queue(*, commit: str) -> bool:
    # the action puts nothing but its queue file on a branch, so one with anything else is a branch of code
    return run_git("ls-tree", "--name-only", commit).splitlines() == [QUEUE_FILE]


def is_stale(*, commit: str) -> bool:
    queue = run_git("show", f"{commit}:{QUEUE_FILE}")
    for line in queue.splitlines():
        ticket = TICKET.fullmatch(line)
        if ticket is None:
            raise CleanupError(f"Kept, since {QUEUE_FILE} holds something other than the action's tickets")
        lock_requested_at = int(ticket[1])
        # a job on a GitHub-hosted runner is stopped after 6 hours, so one this old died without removing its ticket
        if time.time() - lock_requested_at <= SECONDS_PER_DAY:
            return False
    return True


def delete(*, branch: str, commit: str) -> None:
    # the lease makes the remote refuse if a job has asked for the lock since the queue was read from `commit`
    lease = f"--force-with-lease=refs/heads/{branch}:{commit}"
    report = run_git("push", "--porcelain", lease, REMOTE, f":refs/heads/{branch}", check=False)
    if "(stale info)" in report:
        print(f"Kept {branch}: a job has just asked for its lock")  # noqa: T201 # what it did goes in the workflow run's log
    elif "[deleted]" in report:
        print(f"Deleted {branch}")  # noqa: T201 # what it did goes in the workflow run's log
    else:
        raise CleanupError("Could not delete, see git's error above")


def main() -> None:
    problems: list[str] = []
    for branch, commit in fetch_mutex_branches().items():
        if not holds_a_lock_queue(commit=commit):
            continue
        try:
            if is_stale(commit=commit):
                delete(branch=branch, commit=commit)
        except CleanupError as error:
            problems.append(f"{error}: {branch}")
    if problems:
        sys.exit("\n".join(problems))


if __name__ == "__main__":
    main()
