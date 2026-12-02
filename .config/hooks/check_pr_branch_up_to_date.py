"""Refuse to push a branch that has an open pull request while the commit pushed doesn't contain its base's tip.

Run by the `pr-branch-up-to-date` pre-push hook. It isn't about whether a pull request may merge while behind its
base (a merge queue or the repo's settings decide that). It says: when you are pushing anyway, bring the branch up to
date first. Merging the base in locally is cheap, and then the CI this push starts runs against the current base, so a
conflict or a break that only shows up with both together is found now rather than later. It also saves a later push
that only merges the base, which on an open pull request (drafts included) starts another AI review unless the
reviewer is paused first.

pre-commit (and prek) run it once per push, with the ref being pushed in PRE_COMMIT_REMOTE_BRANCH, the commit in
PRE_COMMIT_TO_REF and the remote in PRE_COMMIT_REMOTE_NAME and PRE_COMMIT_REMOTE_URL. A push that only deletes a
branch, or whose commits are all on the remote already, never runs pre-push hooks.

The pull requests are looked up in the repo being pushed to and, when it is a fork, in its parent, and only those
whose head is the branch in the repo being pushed to count: a pull request from a same-named branch in someone else's
fork is not this one. The base's tip is read from the pull request's own repo, so a fork's stale copy of the base
doesn't hide that the branch is behind. Everything about GitHub goes through the GitHub CLI, which has to be installed
and logged in: when it can't answer, the push is refused, so the check is never skipped silently.
"""

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass

HOOK_ID = "pr-branch-up-to-date"
BRANCH_REF_PREFIX = "refs/heads/"
# https://host/owner/name.git, ssh://git@host/owner/name.git and git@host:owner/name.git, each also without the .git,
# which GitHub doesn't require (a GitHub Codespace clones without it)
GITHUB_REMOTE_URL = re.compile(r"^(?:https://|ssh://git@|git@)(?P<host>[^/:]+)[/:](?P<slug>[^/]+/[^/]+?)(?:\.git)?$")


SKIP_INSTRUCTIONS = (
    "To push without the base, skip this check for one push:\n"
    f"    SKIP={HOOK_ID} git push\n"
    "(a script that runs `git push` passes SKIP on to it). Skip it only as a deliberate decision to\n"
    "leave the branch behind for this push, such as while the base is broken, never just to get a push\n"
    "through."
)


class CheckError(Exception):
    pass


@dataclass(frozen=True)
class PushTarget:
    host: str
    repo: str
    branch: str


@dataclass(frozen=True)
class OpenPullRequest:
    repo: str
    number: int
    base: str


def _gh(*args: str, host: str) -> str:
    try:
        return subprocess.run(  # noqa: S603 # gh, with every value as a separate argument
            ["gh", *args],  # noqa: S607 # whichever gh is on PATH, as the person or agent pushing runs it
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except FileNotFoundError as e:
        raise CheckError(
            "The GitHub CLI (gh) isn't installed. Install it (https://cli.github.com) and run `gh auth login`."
        ) from e
    except subprocess.CalledProcessError as e:
        logged_in = subprocess.run(  # noqa: S603 # gh, with every value as a separate argument
            ["gh", "auth", "status", "--hostname", host],  # noqa: S607 # whichever gh is on PATH
            capture_output=True,
            check=False,
        )
        if logged_in.returncode != 0:
            raise CheckError(
                f"The GitHub CLI (gh) isn't logged in to {host}. Run `gh auth login --hostname {host}`."
            ) from e
        raise CheckError(f"`gh {' '.join(args)}` failed:\n{(e.stdout + e.stderr).strip()}") from e


def _push_target(*, remote_ref: str) -> PushTarget:
    remote_url = os.environ["PRE_COMMIT_REMOTE_URL"]
    match = GITHUB_REMOTE_URL.match(remote_url)
    if match is None:
        raise CheckError(f"The push remote's URL ({remote_url}) isn't a GitHub repository URL.")
    return PushTarget(host=match["host"], repo=match["slug"], branch=remote_ref.removeprefix(BRANCH_REF_PREFIX))


def _same_repo(slug: str, other: str) -> bool:
    """Compare owner/name slugs as GitHub does, ignoring case: a remote URL may case them differently from GitHub."""
    return slug.casefold() == other.casefold()


def _repos_to_search(target: PushTarget) -> list[str]:
    repos = [target.repo]
    parent = json.loads(_gh("repo", "view", f"{target.host}/{target.repo}", "--json", "parent", host=target.host))[
        "parent"
    ]
    if parent is not None:
        repos.append(f"{parent['owner']['login']}/{parent['name']}")
    return repos


def _open_pull_requests(*, target: PushTarget, repo: str) -> list[OpenPullRequest]:
    listed = _gh(
        "pr",
        "list",
        "--repo",
        f"{target.host}/{repo}",
        "--head",
        target.branch,
        "--state",
        "open",
        "--json",
        "number,url,baseRefName,headRepository",
        host=target.host,
    )
    pull_requests: list[OpenPullRequest] = []
    for entry in json.loads(listed):
        if entry["headRepository"] is None:
            # the pull request's fork was deleted, so its head can't be the branch being pushed
            continue
        if not _same_repo(entry["headRepository"]["nameWithOwner"], target.repo):
            continue
        pull_requests.append(OpenPullRequest(repo=repo, number=entry["number"], base=entry["baseRefName"]))
    return pull_requests


def _base_tip(*, target: PushTarget, pull_request: OpenPullRequest) -> str:
    return _gh(
        "api",
        "--hostname",
        target.host,
        f"repos/{pull_request.repo}/git/ref/heads/{pull_request.base}",
        "--jq",
        ".object.sha",
        host=target.host,
    ).strip()


def _contains(*, commit: str, ancestor: str) -> bool:
    is_ancestor = subprocess.run(  # noqa: S603 # git, with every value as a separate argument
        ["git", "merge-base", "--is-ancestor", ancestor, commit],  # noqa: S607 # whichever git is on PATH
        capture_output=True,
        check=False,
    )
    if is_ancestor.returncode == 0:
        return True
    return False


def _behind_message(*, target: PushTarget, pull_request: OpenPullRequest) -> str:
    fetch_from = os.environ["PRE_COMMIT_REMOTE_NAME"]
    merge = f"{fetch_from}/{pull_request.base}"
    if pull_request.repo != target.repo:
        fetch_from = f"https://{target.host}/{pull_request.repo}.git"
        merge = "FETCH_HEAD"
    return (
        f"Refusing to push {target.branch}: its open pull request #{pull_request.number} is behind {pull_request.base}.\n"
        "\n"
        f"To fix it, merge {pull_request.base} in and push again:\n"
        f"    git fetch {fetch_from} {pull_request.base}\n"
        f"    git merge {merge}\n"
        "    git push\n"
        "\n" + SKIP_INSTRUCTIONS
    )


def _refusal() -> str | None:
    remote_ref = os.environ["PRE_COMMIT_REMOTE_BRANCH"]
    if not remote_ref.startswith(BRANCH_REF_PREFIX):
        return None
    commit = os.environ.get("PRE_COMMIT_TO_REF")
    if commit is None:
        # pre-commit sets no PRE_COMMIT_TO_REF for a push of a history with no commit on the remote yet, such as a
        # new repository's first push, which can't have a pull request
        return None
    target = _push_target(remote_ref=remote_ref)
    for repo in _repos_to_search(target):
        for pull_request in _open_pull_requests(target=target, repo=repo):
            base_tip = _base_tip(target=target, pull_request=pull_request)
            if not _contains(commit=commit, ancestor=base_tip):
                return _behind_message(target=target, pull_request=pull_request)
    return None


def main() -> int:
    try:
        refusal = _refusal()
    except CheckError as e:
        refusal = (
            "Refusing to push: couldn't tell whether the branch is behind an open pull request's base.\n"
            f"{e}\n"
            "\n" + SKIP_INSTRUCTIONS
        )
    if refusal is None:
        return 0
    print(refusal, file=sys.stderr)  # noqa: T201 # a hook reports to the person or agent pushing on stderr
    return 1


if __name__ == "__main__":
    sys.exit(main())
