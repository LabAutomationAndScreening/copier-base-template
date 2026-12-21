import json
import os
import random
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from dependabot_alerts import Alert
from dependabot_alerts import CallFailedError
from dependabot_alerts import run_within
from faker import Faker
from pydantic import TypeAdapter

from ..fake_gh import make_fake_gh
from ..fake_gh import make_missing_gh

_SCRIPT = Path(__file__).resolve().parents[3] / ".config" / "taskfiles" / "scripts" / "dependabot_alerts.py"
_RECORDED_RESPONSES = Path(__file__).parent / "__recorded_responses__"

_EXIT_NO_ALERTS_READ = 2
_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")


def _alerts_args(repo_path: str) -> list[str]:
    return ["api", f"repos/{repo_path}/dependabot/alerts?state=open&per_page=100", "--paginate", "--slurp"]


# Each printed field, and where GitHub's alert holds it
_FIELD_PATHS: dict[str, tuple[str, ...]] = {
    "number": ("number",),
    "severity": ("security_advisory", "severity"),
    "package": ("dependency", "package", "name"),
    "ecosystem": ("dependency", "package", "ecosystem"),
    "manifest": ("dependency", "manifest_path"),
    "scope": ("dependency", "scope"),
    "vulnerable": ("security_vulnerability", "vulnerable_version_range"),
    "first_patched": ("security_vulnerability", "first_patched_version", "identifier"),
    "ghsa": ("security_advisory", "ghsa_id"),
    "cve": ("security_advisory", "cve_id"),
    "summary": ("security_advisory", "summary"),
    "url": ("html_url",),
}


def _recorded_open_alerts() -> list[Alert]:
    """Return the open alerts GitHub listed for a repo, as one page of the script's own request.

    The file is gh's `--paginate --slurp` answer for a repo generated from this template chain, cut down to the fields
    the script reads, with their values as GitHub returned them. Which repo, and that both alerts are for the same
    advisory, is arbitrary.
    """
    recorded = json.loads((_RECORDED_RESPONSES / "open_alerts.json").read_text(encoding="utf-8"))
    return TypeAdapter(list[list[Alert]]).validate_python(recorded)[0]


def _at(alert: Mapping[str, object], path: tuple[str, ...]) -> object:
    value: object = alert
    for key in path:
        assert isinstance(value, Mapping)
        value = value[key]
    return value


def _expected_line(alert: Alert) -> dict[str, object]:
    """Return the line an alert with a patched version out is printed as."""
    return {field: _at(alert, path) for field, path in _FIELD_PATHS.items()}


def _printed_lines(stdout: str) -> list[dict[str, object]]:
    return [TypeAdapter(dict[str, object]).validate_json(line) for line in stdout.splitlines()]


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

    def test_Given_open_alerts__When_run__Then_it_prints_each_alert_on_its_own_line_with_its_fixed_fields(self):
        alerts = _recorded_open_alerts()
        self.fake_gh.respond(args=_alerts_args(self.repo), stdout=json.dumps([alerts]))

        completed = self._run("--repo", self.repo)

        assert completed.returncode == 0, completed.stderr
        assert _printed_lines(completed.stdout) == [_expected_line(alert) for alert in alerts]

    def test_Given_the_alerts_span_two_pages__When_run__Then_it_prints_the_first_pages_alerts_before_the_seconds(self):
        first, second = _recorded_open_alerts()
        self.fake_gh.respond(args=_alerts_args(self.repo), stdout=json.dumps([[first], [second]]))

        completed = self._run("--repo", self.repo)

        assert completed.returncode == 0, completed.stderr
        assert _printed_lines(completed.stdout) == [_expected_line(first), _expected_line(second)]

    def test_Given_an_alert_has_no_patched_version_yet__When_run__Then_its_first_patched_is_null(self):
        alert = random.choice(_recorded_open_alerts())
        unpatched = {
            **alert,
            "security_vulnerability": {**alert["security_vulnerability"], "first_patched_version": None},
        }
        self.fake_gh.respond(args=_alerts_args(self.repo), stdout=json.dumps([[unpatched]]))

        completed = self._run("--repo", self.repo)

        assert completed.returncode == 0, completed.stderr
        printed = _printed_lines(completed.stdout)
        assert len(printed) == 1
        assert printed[0]["number"] == alert["number"]
        assert printed[0]["first_patched"] is None

    def test_Given_no_open_alerts__When_run__Then_it_prints_nothing_and_exits_0(self):
        self.fake_gh.respond(args=_alerts_args(self.repo), stdout=json.dumps([[]]))

        completed = self._run("--repo", self.repo)

        assert self.fake_gh.calls() == [_alerts_args(self.repo)]
        assert completed.returncode == 0, completed.stderr
        assert completed.stdout == ""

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

    @pytest.mark.parametrize(
        "suffix",
        [
            pytest.param("/issues?x=", id="extra-path-and-query"),
            pytest.param("?per_page=1", id="query"),
            pytest.param("#x", id="fragment"),
            pytest.param("/..", id="extra-segment"),
            pytest.param(" x", id="space"),
            pytest.param("%2Fx", id="escaped-slash"),
        ],
    )
    def test_Given_the_repo_is_not_just_owner_and_name__When_run__Then_it_exits_2_without_calling_gh(self, suffix: str):
        completed = self._run("--repo", f"{self.repo}{suffix}")

        assert completed.returncode == _EXIT_NO_ALERTS_READ
        assert "owner/name" in completed.stderr
        assert "Traceback" not in completed.stderr
        assert completed.stdout == ""
        assert self.fake_gh.calls() == []

    @pytest.mark.parametrize("dots", [".", ".."])
    def test_Given_a_repo_part_is_only_dots__When_run__Then_it_exits_2_without_calling_gh(self, dots: str):
        owner, _ = self.repo.split("/")

        completed = self._run("--repo", f"{owner}/{dots}")

        assert completed.returncode == _EXIT_NO_ALERTS_READ
        assert "owner/name" in completed.stderr
        assert self.fake_gh.calls() == []

    def test_Given_a_repo_name_with_dots_underscores_and_hyphens__When_run__Then_it_reads_that_repos_alerts(self):
        owner, _ = self.repo.split("/")
        repo = f"{owner}/.{self.faker.word()}_{self.faker.word()}-{self.faker.word()}.{self.faker.word()}"
        self.fake_gh.respond(args=_alerts_args(repo), stdout=json.dumps([[]]))

        completed = self._run("--repo", repo)

        assert completed.returncode == 0, completed.stderr
        assert self.fake_gh.calls() == [_alerts_args(repo)]

    def test_Given_gh_is_not_installed__When_run__Then_it_exits_2_naming_gh_on_stderr_and_nothing_on_stdout(self):
        missing_root = self.outside_any_checkout / "without-gh"
        missing_root.mkdir()
        self.fake_gh = make_missing_gh(root=missing_root)

        completed = self._run("--repo", self.repo)

        assert completed.returncode == _EXIT_NO_ALERTS_READ
        assert "gh is not installed or not on PATH" in completed.stderr
        assert "Traceback" not in completed.stderr
        assert completed.stdout == ""


class TestRunWithin:
    """Tests for the time limit on each gh call, directly.

    Through the script, a call that hangs takes its whole time limit.
    """

    def test_When_the_command_outlasts_the_limit__Then_the_error_names_the_command_and_the_limit(self):
        timeout_seconds = 0.1
        command_that_outlasts_it = [sys.executable, "-c", "import time; time.sleep(60)"]

        with pytest.raises(CallFailedError, match=rf"time\.sleep.*timed out after {timeout_seconds} seconds"):
            _ = run_within(command_that_outlasts_it, timeout_seconds=timeout_seconds, env=dict(os.environ))
