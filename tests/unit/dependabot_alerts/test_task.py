import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest
from faker import Faker

from ..fake_gh import make_fake_gh

_SCRIPT = Path(__file__).resolve().parents[3] / ".config" / "taskfiles" / "scripts" / "dependabot_alerts.py"

_EXIT_NO_ALERTS_READ = 2
_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")


def _alerts_args(repo_path: str) -> list[str]:
    return ["api", f"repos/{repo_path}/dependabot/alerts?state=open&per_page=100", "--paginate", "--slurp"]


class TestDependabotAlertsScript:
    """Tests for the dependabot-alerts task's script directly.

    It is a developer script, so nothing public exposes it. Running it as the task does, as its own process with a fake
    `gh` in front of it, covers its exit codes and output.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.faker = faker
        self.fake_gh = make_fake_gh(root=tmp_path)
        self.repo = f"{faker.user_name()}/{faker.slug()}"
        self.outside_any_checkout = tmp_path

    def _run(self, *extra_args: str, tokens: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = {name: value for name, value in os.environ.items() if name not in _TOKEN_NAMES}
        if tokens is not None:
            env |= tokens
        return subprocess.run(  # noqa: S603 # our own script
            [sys.executable, str(_SCRIPT), *extra_args],
            cwd=self.outside_any_checkout,
            check=False,
            capture_output=True,
            text=True,
            env=env | {"PATH": self.fake_gh.path, "FAKE_GH_DIR": str(self.fake_gh.state_dir)},
            timeout=60,
        )

    def _a_token(self) -> dict[str, str]:
        return {random.choice(_TOKEN_NAMES): self.faker.password()}

    def test_Given_the_environments_token_cannot_reach_the_repo__When_a_login_is_stored__Then_it_reads_the_alerts_with_the_stored_login(
        self,
    ):
        self.fake_gh.work_only_with_stored_login()
        self.fake_gh.respond(args=_alerts_args(self.repo), stdout=json.dumps([[]]))

        completed = self._run("--repo", self.repo, tokens=self._a_token())

        assert completed.returncode == 0, completed.stderr
        assert self.fake_gh.calls() == [_alerts_args(self.repo)]

    def test_Given_no_login_is_stored__When_the_environment_has_a_token__Then_it_reads_the_alerts_again_with_the_token(
        self,
    ):
        self.fake_gh.work_only_with_token()
        self.fake_gh.respond(args=_alerts_args(self.repo), stdout=json.dumps([[]]))

        completed = self._run("--repo", self.repo, tokens=self._a_token())

        assert completed.returncode == 0, completed.stderr
        assert self.fake_gh.calls() == [_alerts_args(self.repo), _alerts_args(self.repo)]

    def test_When_run_without_a_repo__Then_it_asks_gh_for_the_alerts_of_the_repo_checked_out_where_it_runs(self):
        # gh fills these placeholders in from the checkout it runs in
        current_repo = "{owner}/{repo}"
        self.fake_gh.respond(args=_alerts_args(current_repo), stdout=json.dumps([[]]))

        completed = self._run()

        assert completed.returncode == 0, completed.stderr
        assert self.fake_gh.calls() == [_alerts_args(current_repo)]

    def test_When_gh_fails__Then_it_exits_2_with_ghs_error_on_stderr_and_nothing_on_stdout(self):
        error = self.faker.sentence()
        self.fake_gh.respond(args=_alerts_args(self.repo), stderr=error, exit_code=1)

        completed = self._run("--repo", self.repo)

        assert completed.returncode == _EXIT_NO_ALERTS_READ
        assert error in completed.stderr
        assert "Traceback" not in completed.stderr
        assert completed.stdout == ""
