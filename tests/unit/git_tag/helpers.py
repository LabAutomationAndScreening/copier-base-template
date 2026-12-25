import os
import subprocess
import sys
from pathlib import Path

from ..hooks.helpers import git

SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "template"
    / "template"
    / ".github"
    / "workflows"
    / "{% if template_publishes_releases %}git_tag.py{% endif %}"
)

# git as a release workflow's runner has it: no identity configured, and useConfigOnly stops git from making one up from
# the machine's user and host names
_RUNNER_ENV = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")} | {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "user.useConfigOnly",
    "GIT_CONFIG_VALUE_0": "true",
}


def run_git_tag(*args: str, checkout: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 # our own script
        [sys.executable, str(SCRIPT), *args],
        cwd=checkout,
        check=False,
        capture_output=True,
        text=True,
        env=_RUNNER_ENV,
        timeout=60,
    )


def refs(repo: Path) -> dict[str, str]:
    """Return the commit or tag object each ref of `repo` points to, by the ref's full name."""
    listing = git("for-each-ref", "--format=%(refname) %(objectname)", cwd=repo)
    return dict(line.split(" ") for line in listing.splitlines())
