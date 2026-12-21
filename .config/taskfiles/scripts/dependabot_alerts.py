# /// script
# requires-python = ">=3.12"
# ///
"""Print a repository's open Dependabot alerts, one JSON object per line.

Every open alert is printed, whatever its severity or ecosystem; nothing printed means none are open. Each object holds
a fixed set of the alert's fields, enough to triage it; its `url` leads to the full advisory.

Exit 2 means the alerts couldn't be read: nothing on stdout, and gh's error on stderr.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from typing import TypedDict

_GH_TIMEOUT_SECONDS = 30
# gh's exit status when it has no credentials at all (`gh help exit-codes`)
_GH_EXIT_AUTH_REQUIRED = 4
_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")
# argparse's own status for bad arguments, so every exit without the alerts has the same one
_EXIT_NO_ALERTS_READ = 2
# Two parts of the characters GitHub allows in owner and repository names, so nothing else can reach the API path
_OWNER_AND_NAME = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")


class CallFailedError(Exception):
    pass


class _Package(TypedDict):
    name: str
    ecosystem: str


class _Dependency(TypedDict):
    package: _Package
    manifest_path: str
    scope: str | None


class _Advisory(TypedDict):
    severity: str
    ghsa_id: str
    cve_id: str | None
    summary: str


class _PatchedVersion(TypedDict):
    identifier: str


class _Vulnerability(TypedDict):
    vulnerable_version_range: str
    first_patched_version: _PatchedVersion | None


# What json.loads returns is declared, not checked, to have GitHub's documented shape: checking it would take a library,
# and the task runs this with a bare python3, so there is none.
class Alert(TypedDict):
    number: int
    html_url: str
    dependency: _Dependency
    security_advisory: _Advisory
    security_vulnerability: _Vulnerability


def run_within(args: list[str], *, timeout_seconds: float, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 # gh is the only executable, and every value is its own argument
            args, check=False, capture_output=True, text=True, timeout=timeout_seconds, env=env
        )
    except subprocess.TimeoutExpired as e:
        raise CallFailedError(str(e)) from e
    except FileNotFoundError as e:
        raise CallFailedError(f"{args[0]} is not installed or not on PATH: {e}") from e


def _gh_api(path: str, *options: str) -> str:
    """Return gh's answer, asked for with the stored login, or with the environment's token when none is stored.

    gh itself prefers the token, but the GITHUB_TOKEN a codespace injects reaches only the codespace's own repository,
    and reading Dependabot alerts takes more than it grants. wait_for_ai_review.py chooses the same way.
    """
    args = ["gh", "api", path, *options]
    env_without_tokens = {name: value for name, value in os.environ.items() if name not in _TOKEN_NAMES}
    completed = run_within(args, timeout_seconds=_GH_TIMEOUT_SECONDS, env=env_without_tokens)
    if completed.returncode == _GH_EXIT_AUTH_REQUIRED:
        completed = run_within(args, timeout_seconds=_GH_TIMEOUT_SECONDS, env=dict(os.environ))
    if completed.returncode != 0:
        raise CallFailedError(f"{completed.args} exited with {completed.returncode}:\n{completed.stderr}")
    return completed.stdout


def _fields(alert: Alert) -> dict[str, object]:
    first_patched_version = alert["security_vulnerability"]["first_patched_version"]
    first_patched: str | None = None
    if first_patched_version is not None:
        first_patched = first_patched_version["identifier"]
    return {
        "number": alert["number"],
        "severity": alert["security_advisory"]["severity"],
        "package": alert["dependency"]["package"]["name"],
        "ecosystem": alert["dependency"]["package"]["ecosystem"],
        "manifest": alert["dependency"]["manifest_path"],
        "scope": alert["dependency"]["scope"],
        "vulnerable": alert["security_vulnerability"]["vulnerable_version_range"],
        "first_patched": first_patched,
        "ghsa": alert["security_advisory"]["ghsa_id"],
        "cve": alert["security_advisory"]["cve_id"],
        "summary": alert["security_advisory"]["summary"],
        "url": alert["html_url"],
    }


def _is_owner_and_name(repo: str) -> bool:
    if _OWNER_AND_NAME.fullmatch(repo) is None:
        return False
    return all(part not in (".", "..") for part in repo.split("/"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("--repo", help="owner/name (default: the repository checked out in the current directory)")
    args = parser.parse_args()
    repo_path: str | None = args.repo
    if repo_path is None:
        # gh fills these in from the current directory's checkout
        repo_path = "{owner}/{repo}"
    elif not _is_owner_and_name(repo_path):
        # The repo goes into the API path as it is, so anything else in it would ask GitHub for something other than alerts
        parser.error(f"--repo must be owner/name, got {repo_path!r}")
    try:
        answer = _gh_api(f"repos/{repo_path}/dependabot/alerts?state=open&per_page=100", "--paginate", "--slurp")
    except CallFailedError as e:
        print(e, file=sys.stderr)  # noqa: T201 # the error is the script's output when there are no alerts to print
        return _EXIT_NO_ALERTS_READ
    # --slurp gathers every page gh fetched into one list of pages
    pages: list[list[Alert]] = json.loads(answer)
    for page in pages:
        for alert in page:
            print(json.dumps(_fields(alert)))  # noqa: T201 # one line per alert is the script's output
    return 0


if __name__ == "__main__":
    sys.exit(main())
