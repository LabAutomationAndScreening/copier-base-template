"""Run the GitHub CLI for the taskfiles' scripts, which import this by name from the folder they run from."""

import os
import subprocess

_GH_TIMEOUT_SECONDS = 30
# gh's exit status when it has no credentials at all (`gh help exit-codes`)
_GH_EXIT_AUTH_REQUIRED = 4
_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")
# gh takes {owner}/{repo} from this over the checkout's remote, and a path that names its repo doesn't need it
_REPO_OVERRIDE = "GH_REPO"


class CallFailedError(Exception):
    pass


def run_within(args: list[str], *, timeout_seconds: float, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 # the callers' commands are gh and their own repo's scripts, and every value is its own argument
            args, check=False, capture_output=True, text=True, timeout=timeout_seconds, env=env
        )
    except subprocess.TimeoutExpired as e:
        raise CallFailedError(str(e)) from e
    except FileNotFoundError as e:
        raise CallFailedError(f"{args[0]} is not installed or not on PATH: {e}") from e
    except OSError as e:
        raise CallFailedError(f"{args[0]} could not be run: {e}") from e


def output(completed: subprocess.CompletedProcess[str]) -> str:
    if completed.returncode != 0:
        raise CallFailedError(f"{completed.args} exited with {completed.returncode}:\n{completed.stderr}")
    return completed.stdout


def gh_api(path: str, *options: str) -> str:
    """Return gh's answer, asked for with the stored login, or with the environment's token when none is stored.

    gh itself prefers the token, but the GITHUB_TOKEN a codespace injects reaches only the codespace's own repository.
    pr-comments' read.py chooses the same way. GH_REPO is left out of both, so `{owner}/{repo}` in the path always
    means the repository checked out in the current directory.
    """
    args = ["gh", "api", path, *options]
    env = {name: value for name, value in os.environ.items() if name != _REPO_OVERRIDE}
    env_without_tokens = {name: value for name, value in env.items() if name not in _TOKEN_NAMES}
    completed = run_within(args, timeout_seconds=_GH_TIMEOUT_SECONDS, env=env_without_tokens)
    if completed.returncode == _GH_EXIT_AUTH_REQUIRED:
        completed = run_within(args, timeout_seconds=_GH_TIMEOUT_SECONDS, env=env)
    return output(completed)
