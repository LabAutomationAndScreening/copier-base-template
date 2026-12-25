import os
import random
import subprocess
import sys
from pathlib import Path

from ..hooks.helpers import PROJECT_ROOT
from ..hooks.helpers import REMOTE_NAME
from ..hooks.helpers import commit
from ..hooks.helpers import git

_SCRIPT = (
    PROJECT_ROOT
    / "template"
    / "template"
    / ".github"
    / "workflows"
    / "{% if template_publishes_releases %}git_tag.py{% endif %}"
)


def _random_version() -> str:
    return ".".join(str(random.randint(0, 99)) for _ in range(3))


class TestPushTagToRemote:
    """Tests for git_tag.py directly.

    Nothing public exposes it: only the release workflow of a repository generated from the child templates runs it.
    """

    def test_Given_a_local_branch_named_like_the_tag__When_pushing_the_tag__Then_only_the_tag_reaches_the_remote_at_the_current_commit(
        self, tmp_path: Path
    ):
        version = _random_version()
        tag = f"v{version}"
        remote = tmp_path / "remote.git"
        clone = tmp_path / "clone"
        _ = git("init", "--bare", str(remote), cwd=tmp_path)
        _ = git("clone", "--origin", REMOTE_NAME, str(remote), str(clone), cwd=tmp_path)
        branch_commit = commit(repo=clone, message="on the branch named like the tag")
        _ = git("branch", tag, cwd=clone)
        current_commit = commit(repo=clone, message="released")
        assert current_commit != branch_commit

        result = subprocess.run(  # noqa: S603 # this repo's own script with the test's own arguments
            [sys.executable, str(_SCRIPT), "--version", version, "--push-tag-to-remote", "--remote", REMOTE_NAME],
            cwd=clone,
            check=False,
            capture_output=True,
            text=True,
            # a global or system git config (such as tag signing) would change what the script's git commands do
            env=os.environ | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        )

        assert result.returncode == 0, result.stderr
        assert git("ls-remote", REMOTE_NAME, cwd=clone) == f"{current_commit}\trefs/tags/{tag}"
