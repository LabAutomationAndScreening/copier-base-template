"""Refuse to push a branch that has an open pull request while the commit pushed doesn't contain its base's tip.

Run by the `pr-branch-up-to-date` pre-push hook. It isn't about whether a pull request may merge while behind its
base (a merge queue or the repo's settings decide that). It says: when you are pushing anyway, bring the branch up to
date first. Merging the base in locally is cheap, and then the CI this push starts runs against the current base, so a
conflict or a break that only shows up with both together is found now rather than later. It also saves a later push
that only merges the base, which on an open pull request (drafts included) starts another AI review unless the
reviewer is paused first.

pre-commit (and prek) run it once per push, with the ref being pushed in PRE_COMMIT_REMOTE_BRANCH, the local ref it
comes from in PRE_COMMIT_LOCAL_BRANCH, the commit in PRE_COMMIT_TO_REF (left unset when the pushed history's first
commit the remote lacks is a root, as in a new repository's first push or an orphan history pushed over a branch) and
the remote in PRE_COMMIT_REMOTE_NAME and PRE_COMMIT_REMOTE_URL. A push that only deletes a
branch, or whose commits are all on the remote already, never runs pre-push hooks. A push of several branches at once
hands pre-commit's hook only the first branch with new commits, so only that one is checked: seeing every branch would
take a git hook outside pre-commit, and this check saves a review and a CI run rather than guarding anything CI and
the merge don't also see.

The pull requests are looked up in the repo being pushed to and, when it is a fork, in its parent, and only those
whose head is the branch in the repo being pushed to count: a pull request from a same-named branch in someone else's
fork is not this one. The base's tip is read from the pull request's own repo, so a fork's stale copy of the base
doesn't hide that the branch is behind. A shallow clone can't show whether the commit contains that tip, so its push
is refused with a note to fetch the full history instead. If that refusal gets in the way often for people who work in
shallow clones on purpose, a way to check such a push without the history: ask GitHub whether the pull request's
current head already contains the base (a compare of the base with the head), and check locally that the pushed
commit only adds commits on top of that head; let the push through when both hold, and refuse it otherwise.

Everything about GitHub goes through the GitHub CLI, which has to be installed and logged in: when it can't answer,
the push is refused, so the check is never skipped silently.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from dataclasses import replace
from urllib.parse import quote

HOOK_ID = "pr-branch-up-to-date"
BRANCH_REF_PREFIX = "refs/heads/"
# https://host/owner/name.git, ssh://git@host/owner/name.git and git@host:owner/name.git, each also without the .git,
# which GitHub doesn't require (a GitHub Codespace clones without it); the https form may carry credentials
# (https://user:token@host/...), as a CI job's remote often does
GITHUB_REMOTE_URL = re.compile(
    r"^(?:https://(?:[^@/]+@)?|ssh://git@|git@)(?P<host>[^/:@]+)[/:](?P<slug>[^/]+/[^/]+?)(?:\.git)?$"
)
# GitHub's SSH over the HTTPS port, for networks that block port 22: its host and port stand in for github.com's
# (https://docs.github.com/en/authentication/troubleshooting-ssh/using-ssh-over-the-https-port)
SSH_OVER_HTTPS_PORT = re.compile(r"^ssh://git@ssh\.github\.com:443/")


SKIP_INSTRUCTIONS = (
    "To push without the base, repeat your push with this check skipped:\n"
    f"    SKIP={HOOK_ID} <your git push command>\n"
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


def _without_credentials(url: str) -> str:
    """Return the URL to print in its place: git hands the hook the push URL as configured, credentials included.

    Only an http(s) URL's user name and password are dropped: an ssh URL's "git@" names the account to connect as,
    not a secret, and a command printed without it would fail.
    """
    scheme, separator, rest = url.partition("://")
    if separator == "":
        return url
    if not scheme.startswith("http"):
        return url
    authority, slash, path = rest.partition("/")
    if "@" not in authority:
        return url
    return f"{scheme}://{authority.rsplit('@', 1)[1]}{slash}{path}"


def _push_target(*, remote_ref: str) -> PushTarget:
    remote_url = os.environ["PRE_COMMIT_REMOTE_URL"]
    # only to read the repo and API host: git keeps using the URL as given
    match = GITHUB_REMOTE_URL.match(SSH_OVER_HTTPS_PORT.sub("ssh://git@github.com/", remote_url))
    if match is None:
        raise CheckError(f"The push remote's URL ({_without_credentials(remote_url)}) isn't a GitHub repository URL.")
    return PushTarget(host=match["host"], repo=match["slug"], branch=remote_ref.removeprefix(BRANCH_REF_PREFIX))


def _same_repo(slug: str, other: str) -> bool:
    """Compare owner/name slugs as GitHub does, ignoring case: a remote URL may case them differently from GitHub."""
    return slug.casefold() == other.casefold()


@dataclass(frozen=True)
class PushedRepo:
    # the owner's login as GitHub spells it, whatever case the remote URL uses
    owner: str
    # owner/name as GitHub has it now: a remote URL may still name a renamed repo by its old name, which GitHub
    # redirects, while pull requests report the new one
    repo: str
    # the repos whose open pull requests may have the pushed branch as their head: the pushed repo, and its parent
    # when it is a fork
    repos_to_search: list[str]


def _pushed_repo(target: PushTarget) -> PushedRepo:
    viewed = json.loads(
        _gh("repo", "view", f"{target.host}/{target.repo}", "--json", "owner,name,parent", host=target.host)
    )
    current = f"{viewed['owner']['login']}/{viewed['name']}"
    repos = [current]
    parent = viewed["parent"]
    if parent is not None:
        repos.append(f"{parent['owner']['login']}/{parent['name']}")
    return PushedRepo(owner=viewed["owner"]["login"], repo=current, repos_to_search=repos)


def _open_pull_requests(*, target: PushTarget, owner: str, repo: str) -> list[OpenPullRequest]:
    # GitHub matches the head by its owner as well as its branch, so a same-named branch in someone else's fork isn't
    # listed, and --paginate --slurp returns every page, as a list of pages
    pages = json.loads(
        _gh(
            "api",
            "--hostname",
            target.host,
            "--method",
            "GET",
            f"repos/{repo}/pulls",
            "-f",
            "state=open",
            "-f",
            f"head={owner}:{target.branch}",
            "--paginate",
            "--slurp",
            host=target.host,
        )
    )
    pull_requests: list[OpenPullRequest] = []
    for entry in (entry for page in pages for entry in page):
        head_repo = entry["head"]["repo"]
        if head_repo is None:
            # the pull request's fork was deleted, so its head can't be the branch being pushed
            continue
        if not _same_repo(head_repo["full_name"], target.repo):
            continue
        pull_requests.append(OpenPullRequest(repo=repo, number=entry["number"], base=entry["base"]["ref"]))
    return pull_requests


def _base_tip(*, target: PushTarget, pull_request: OpenPullRequest) -> str:
    # gh sends the path as given, and a branch name may hold "#", "?" or "%"; "/" stays, as nested refs need it
    return _gh(
        "api",
        "--hostname",
        target.host,
        f"repos/{pull_request.repo}/git/ref/heads/{quote(pull_request.base, safe='/')}",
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
    # any other status, not only 1, means not contained: a failure is the ancestor missing from this clone, and a
    # complete clone holds every ancestor of its own commits (a shallow clone doesn't, which _refusal tells apart)
    return False


def _is_shallow() -> bool:
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],  # noqa: S607 # whichever git is on PATH
        capture_output=True,
        check=True,
        text=True,
    )
    if shallow.stdout.strip() == "true":
        return True
    return False


def _pushed_branch_not_checked_out() -> str | None:
    """Return the local branch being pushed when another one is checked out, as in `git push origin topic:review`.

    The merge the refusal prints has to go into that branch, not the checked-out one.
    """
    local_ref = os.environ["PRE_COMMIT_LOCAL_BRANCH"]
    if not local_ref.startswith(BRANCH_REF_PREFIX):
        # HEAD, the checkout itself (a commit pushed by name never gets here: _commit_pushed_by_name handles it)
        return None
    local_branch = local_ref.removeprefix(BRANCH_REF_PREFIX)
    checked_out = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],  # noqa: S607 # whichever git is on PATH
        capture_output=True,
        text=True,
        check=False,
    )
    if checked_out.stdout.strip() == local_branch:
        return None
    return local_branch


def _commit_pushed_by_name() -> str | None:
    """Return the push's source when it names a commit rather than a branch or HEAD, as in `git push origin 1a2b3c:x`.

    Git hands the hook the source as typed (a SHA, or an expression like HEAD~1), and a merge into a branch leaves that
    commit as it is, so repeating the push would push the same commit again.
    """
    local_ref = os.environ["PRE_COMMIT_LOCAL_BRANCH"]
    if local_ref == "HEAD":
        return None
    if local_ref.startswith(BRANCH_REF_PREFIX):
        return None
    return local_ref


def _behind_message(*, target: PushTarget, pull_request: OpenPullRequest) -> str:
    # the URL the push goes to, which the pull request and its base's tip were read from: the remote's name would fetch
    # from its fetch URL, which may be another repo
    fetch_from = _without_credentials(os.environ["PRE_COMMIT_REMOTE_URL"])
    if pull_request.repo != target.repo:
        fetch_from = f"https://{target.host}/{pull_request.repo}.git"
    # FETCH_HEAD rather than <remote>/<base>: a fetch by name updates <remote>/<base> only where the clone's fetch
    # mapping covers it, which a --single-branch clone's doesn't, and a fork's remote doesn't name the base's repo
    merge = [f"git fetch {shlex.quote(fetch_from)} {shlex.quote(pull_request.base)}", "git merge FETCH_HEAD"]
    pushed_commit = _commit_pushed_by_name()
    if pushed_commit is not None:
        remote = shlex.quote(_without_credentials(os.environ["PRE_COMMIT_REMOTE_NAME"]))
        commands = [
            f"git switch --create <new-branch> {shlex.quote(pushed_commit)}",
            *merge,
            f"git push {remote} HEAD:{shlex.quote(target.branch)}",
        ]
        how = f"merge {pull_request.base} into a new branch at the commit you pushed, and push that"
        closing = ""
    else:
        commands = []
        switch_to = _pushed_branch_not_checked_out()
        if switch_to is not None:
            commands.append(f"git switch {shlex.quote(switch_to)}")
        commands.extend(merge)
        how = f"merge {pull_request.base} in and push again"
        # the push itself, not a bare `git push`, which would go to the branch's upstream rather than where it was going
        closing = "then repeat your push.\n"
    return (
        f"Refusing to push {target.branch}: its open pull request #{pull_request.number} is behind {pull_request.base}.\n"
        "\n"
        f"To fix it, {how}:\n"
        + "".join(f"    {command}\n" for command in commands)
        + closing
        + "\n"
        + SKIP_INSTRUCTIONS
    )


def _shallow_message(*, target: PushTarget, pull_request: OpenPullRequest) -> str:
    return (
        f"Refusing to push {target.branch}: this clone is shallow, so git can't tell whether it contains the tip of "
        f"{pull_request.base}, the base of its open pull request #{pull_request.number}.\n"
        "\n"
        "To fix it, fetch the rest of the history and push again:\n"
        # a push straight to a URL hands the hook that URL, credentials included, as the remote's name
        f"    git fetch --unshallow {shlex.quote(_without_credentials(os.environ['PRE_COMMIT_REMOTE_NAME']))}\n"
        "then repeat your push.\n"
        "\n" + SKIP_INSTRUCTIONS
    )


def _remote_has_branch(remote_ref: str) -> bool:
    # the URL the push goes to: a remote's name would query its fetch URL, which may be another repo (an upstream it
    # fetches from, while it pushes to a fork)
    remote = os.environ["PRE_COMMIT_REMOTE_URL"]
    listed = subprocess.run(  # noqa: S603 # git, with every value as a separate argument
        ["git", "ls-remote", "--exit-code", remote, remote_ref],  # noqa: S607 # whichever git is on PATH
        capture_output=True,
        text=True,
        check=False,
    )
    if listed.returncode == 0:
        return True
    if listed.returncode == 2:  # noqa: PLR2004 # git ls-remote --exit-code's status for "no matching ref"
        return False
    shown_remote = _without_credentials(remote)
    command = f"git ls-remote {shown_remote} {remote_ref}"
    if shown_remote != remote:
        # git's own messages leave credentials out, but a trace (turned on by an environment variable or by config)
        # writes the command git ran, URL included, so with credentials in the URL its output isn't quoted at all
        raise CheckError(
            f"`{command}` failed. Its output is left out because the push URL carries credentials: run it against "
            "the push URL to see why."
        )
    raise CheckError(f"`{command}` failed:\n{listed.stderr.strip()}")


def _pushed_commit(remote_ref: str) -> str | None:
    """Return the commit being pushed, or None when the push creates the branch from a history the remote lacks.

    Without PRE_COMMIT_TO_REF, a branch the remote doesn't have yet can't be an open pull request's head (deleting a
    pull request's head branch closes it), so it needs no check, nor gh; an existing one is checked on the commit its
    local ref points to.
    """
    commit = os.environ.get("PRE_COMMIT_TO_REF")
    if commit is not None:
        return commit
    if not _remote_has_branch(remote_ref):
        return None
    return subprocess.run(  # noqa: S603 # git, with every value as a separate argument
        ["git", "rev-parse", "--verify", f"{os.environ['PRE_COMMIT_LOCAL_BRANCH']}^{{commit}}"],  # noqa: S607 # whichever git is on PATH
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _refusal() -> str | None:
    remote_ref = os.environ["PRE_COMMIT_REMOTE_BRANCH"]
    if not remote_ref.startswith(BRANCH_REF_PREFIX):
        return None
    commit = _pushed_commit(remote_ref)
    if commit is None:
        return None
    target = _push_target(remote_ref=remote_ref)
    pushed_repo = _pushed_repo(target)
    target = replace(target, repo=pushed_repo.repo)
    for repo in pushed_repo.repos_to_search:
        for pull_request in _open_pull_requests(target=target, owner=pushed_repo.owner, repo=repo):
            base_tip = _base_tip(target=target, pull_request=pull_request)
            if not _contains(commit=commit, ancestor=base_tip):
                if _is_shallow():
                    return _shallow_message(target=target, pull_request=pull_request)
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
