import os
import random
import shlex
import shutil
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

from ..hooks.helpers import REMOTE_NAME
from ..hooks.helpers import git

SCRIPT = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "delete_stale_mutex_branches.py"
QUEUE_FILE = "mutex_queue"
# the script takes a job for dead a day after it asked for the lock; the gap on the live side is time for the test to run
OLDEST_LIVE_AGE = timedelta(days=1) - timedelta(minutes=5)
YOUNGEST_DEAD_AGE = timedelta(days=1) + timedelta(seconds=1)


def run_cleanup(*, checkout: Path, path: str = os.environ["PATH"]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 # our own script
        [sys.executable, str(SCRIPT)],
        cwd=checkout,
        check=False,
        capture_output=True,
        text=True,
        env=os.environ | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PATH": path},
        timeout=60,
    )


def ticket(*, age: timedelta, suffix: str = "-default") -> str:
    """Return the line gh-action-mutex adds to the queue for a job that asked for the lock `age` ago."""
    requested_at = int(time.time() - age.total_seconds())
    return f"{random.randint(10**10, 10**11)}-{requested_at}-{random.randint(0, 999)}{suffix}\n"


def commit_queue(*, repo: Path, queue: str) -> None:
    _ = (repo / QUEUE_FILE).write_text(queue, encoding="utf-8")
    _ = git("add", QUEUE_FILE, cwd=repo)
    _ = git("commit", "-m", "queue", cwd=repo)


def push_mutex_branch(*, repo: Path, branch: str, queue: str) -> None:
    """Push `branch` as gh-action-mutex does: with no history in common with the code, holding only its queue file."""
    _ = git("switch", "--orphan", branch, cwd=repo)
    commit_queue(repo=repo, queue=queue)
    _ = git("push", REMOTE_NAME, branch, cwd=repo)


def path_where_git_push_comes_second(*, first_push_from: Path, branch: str, folder: Path) -> str:
    """Return a PATH whose `git push` first pushes `branch` from another clone, as a job that got there just before."""
    real_git = shutil.which("git")
    assert real_git is not None
    first_push = shlex.join([real_git, "-C", str(first_push_from), "push", REMOTE_NAME, branch])
    folder.mkdir()
    wrapper = folder / "git"
    _ = wrapper.write_text(
        f'#!/bin/sh\nif [ "$1" = push ]; then {first_push} || exit; fi\nexec {shlex.quote(real_git)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return f"{folder}{os.pathsep}{os.environ['PATH']}"


def branches(repo: Path) -> list[str]:
    return git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads", cwd=repo).splitlines()


def refuse_to_delete(*, remote: Path, branch: str) -> None:
    """Make `remote` turn down any change to `branch`, as GitHub does for a ruleset or a token without write access."""
    hook = remote / "hooks" / "update"
    _ = hook.write_text(f'#!/bin/sh\n[ "$1" != {shlex.quote(f"refs/heads/{branch}")} ]\n', encoding="utf-8")
    hook.chmod(0o755)
