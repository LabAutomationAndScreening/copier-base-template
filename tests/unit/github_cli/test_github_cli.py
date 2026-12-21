import os
import random
import sys
from pathlib import Path

import pytest
from faker import Faker
from github_cli import CallFailedError
from github_cli import gh_api
from github_cli import run_within

from ..fake_gh import make_fake_gh

_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")


class TestRunWithin:
    """Tests for run_within directly.

    Through a script, a call that hangs takes its whole time limit, several times over.
    """

    def test_When_the_command_outlasts_the_limit__Then_the_error_names_the_command_and_the_limit(self):
        timeout_seconds = 0.1
        command_that_outlasts_it = [sys.executable, "-c", "import time; time.sleep(60)"]

        with pytest.raises(CallFailedError, match=rf"time\.sleep.*timed out after {timeout_seconds} seconds"):
            _ = run_within(command_that_outlasts_it, timeout_seconds=timeout_seconds, env=dict(os.environ))

    def test_When_the_executable_is_not_installed__Then_the_error_names_it(self, faker: Faker):
        missing = f"no-such-executable-{faker.uuid4()}"

        with pytest.raises(CallFailedError, match=rf"{missing} is not installed or not on PATH"):
            _ = run_within([missing], timeout_seconds=1, env=dict(os.environ))

    def test_When_the_executable_cannot_be_run__Then_the_error_says_so(self, tmp_path: Path, faker: Faker):
        not_executable = tmp_path / faker.word()
        _ = not_executable.write_text("", encoding="utf-8")
        not_executable.chmod(0o644)

        with pytest.raises(CallFailedError, match=rf"{not_executable} could not be run"):
            _ = run_within([str(not_executable)], timeout_seconds=1, env=dict(os.environ))


class TestGhApi:
    """Tests for gh_api, run in this process against the fake gh."""

    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self.faker = faker
        self.monkeypatch = monkeypatch
        self.fake_gh = make_fake_gh(root=tmp_path)
        self.path = f"repos/{faker.user_name()}/{faker.slug()}/{faker.word()}"
        for name in _TOKEN_NAMES:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("PATH", self.fake_gh.path)
        monkeypatch.setenv("FAKE_GH_DIR", str(self.fake_gh.state_dir))

    def _set_a_token(self) -> None:
        self.monkeypatch.setenv(random.choice(_TOKEN_NAMES), self.faker.password())

    def test_Given_the_environments_token_cannot_reach_the_repo__When_a_login_is_stored__Then_it_returns_ghs_answer_from_the_stored_login(
        self,
    ):
        self._set_a_token()
        self.fake_gh.work_only_with_stored_login()
        answer = self.faker.sentence()
        self.fake_gh.respond(args=["api", self.path], stdout=answer)

        returned = gh_api(self.path)

        assert returned == answer
        assert self.fake_gh.calls() == [["api", self.path]]

    def test_Given_no_login_is_stored__When_the_environment_has_a_token__Then_it_asks_again_with_the_token(self):
        self._set_a_token()
        self.fake_gh.work_only_with_token()
        answer = self.faker.sentence()
        self.fake_gh.respond(args=["api", self.path], stdout=answer)

        returned = gh_api(self.path)

        assert returned == answer
        assert self.fake_gh.calls() == [["api", self.path], ["api", self.path]]

    @pytest.mark.parametrize("login", ["stored-login", "token"])
    def test_Given_GH_REPO_is_set__When_called__Then_gh_runs_without_it(self, login: str):
        self.monkeypatch.setenv("GH_REPO", f"{self.faker.user_name()}/{self.faker.slug()}")
        self.fake_gh.refuse_gh_repo()
        if login == "token":
            self._set_a_token()
            self.fake_gh.work_only_with_token()
        answer = self.faker.sentence()
        self.fake_gh.respond(args=["api", self.path], stdout=answer)

        returned = gh_api(self.path)

        assert returned == answer

    def test_When_given_options__Then_they_follow_the_path(self):
        options = [f"--{self.faker.word()}", f"--{self.faker.word()}"]
        answer = self.faker.sentence()
        self.fake_gh.respond(args=["api", self.path, *options], stdout=answer)

        returned = gh_api(self.path, *options)

        assert returned == answer

    def test_When_gh_fails__Then_the_error_holds_ghs_exit_status_and_stderr(self):
        error = self.faker.sentence()
        exit_code = random.choice([1, 2])
        self.fake_gh.respond(args=["api", self.path], stderr=error, exit_code=exit_code)

        with pytest.raises(CallFailedError, match=rf"exited with {exit_code}:\n{error}"):
            _ = gh_api(self.path)
