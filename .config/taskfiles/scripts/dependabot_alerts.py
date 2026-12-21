# /// script
# requires-python = ">=3.12"
# ///
"""Print a repository's open Dependabot alerts."""

import argparse
import os
import subprocess
import sys

_GH_TIMEOUT_SECONDS = 30
# gh's exit status when it has no credentials at all (`gh help exit-codes`)
_GH_EXIT_AUTH_REQUIRED = 4
_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")
# argparse's own status for bad arguments, so every exit without the alerts has the same one
_EXIT_NO_ALERTS_READ = 2


class CallFailedError(Exception):
    pass


def _run_gh(args: list[str], *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 # gh is the only executable, and every value is its own argument
        args, check=False, capture_output=True, text=True, timeout=_GH_TIMEOUT_SECONDS, env=env
    )


def _gh_api(path: str, *options: str) -> str:
    """Return gh's answer, asked for with the stored login, or with the environment's token when none is stored.

    gh itself prefers the token, but the GITHUB_TOKEN a codespace injects reaches only the codespace's own repository,
    and reading Dependabot alerts takes more than it grants. wait_for_ai_review.py chooses the same way.
    """
    args = ["gh", "api", path, *options]
    env_without_tokens = {name: value for name, value in os.environ.items() if name not in _TOKEN_NAMES}
    completed = _run_gh(args, env=env_without_tokens)
    if completed.returncode == _GH_EXIT_AUTH_REQUIRED:
        completed = _run_gh(args, env=dict(os.environ))
    if completed.returncode != 0:
        raise CallFailedError(f"{completed.args} exited with {completed.returncode}:\n{completed.stderr}")
    return completed.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("--repo", help="owner/name (default: the repository checked out in the current directory)")
    args = parser.parse_args()
    repo_path: str | None = args.repo
    if repo_path is None:
        # gh fills these in from the current directory's checkout
        repo_path = "{owner}/{repo}"
    try:
        _ = _gh_api(f"repos/{repo_path}/dependabot/alerts?state=open&per_page=100", "--paginate", "--slurp")
    except CallFailedError as e:
        print(e, file=sys.stderr)  # noqa: T201 # the error is the script's output when there are no alerts to print
        return _EXIT_NO_ALERTS_READ
    return 0


if __name__ == "__main__":
    sys.exit(main())
