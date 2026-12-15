import json
import os
import random
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from faker import Faker
from wait_for_ai_review import MAX_CONSECUTIVE_FAILED_POLLS
from wait_for_ai_review import CallFailedError
from wait_for_ai_review import run_within

from ..fake_gh import make_fake_gh
from .helpers import PullRequestOnGitHub
from .helpers import github_time
from .helpers import in_progress
from .helpers import recorded_check_runs

_SCRIPT = Path(__file__).resolve().parents[3] / ".config" / "taskfiles" / "scripts" / "wait_for_ai_review.py"

_EXIT_NO_VERDICT = 2
_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")
# So short that a test never sits out a poll, yet a whole poll still passes between two looks at the pull request
_POLL_AT_ONCE = ("--poll-seconds", "0.01")


class TestWaitForAiReviewScript:
    """Tests for the wait-for-ai-review task's script directly.

    It is a developer script, so nothing public exposes it. Running it as the task does, as its own process with a fake
    `gh` in front of it, covers its exit codes and output, and pr-comments' read.py, which it runs in turn.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.faker = faker
        self.fake_gh = make_fake_gh(root=tmp_path)
        self.pull_request = PullRequestOnGitHub(fake_gh=self.fake_gh, faker=faker)
        self.outside_any_checkout = tmp_path

    def _run(self, *extra_args: str) -> subprocess.CompletedProcess[str]:
        return self._run_without_repo("--repo", self.pull_request.repo, *extra_args)

    def _run_without_repo(self, *extra_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 # our own script
            [sys.executable, str(_SCRIPT), str(self.pull_request.number), *extra_args],
            cwd=self.outside_any_checkout,
            check=False,
            capture_output=True,
            text=True,
            env=os.environ | {"PATH": self.fake_gh.path, "FAKE_GH_DIR": str(self.fake_gh.state_dir)},
            timeout=60,
        )

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_nothing_is_open__Then_it_prints_reviewed_for_that_head_and_exits_0(
        self,
    ):
        self.pull_request.respond_check_runs(recorded_check_runs("success"))

        completed = self._run()

        assert completed.returncode == 0, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "reviewed"
        assert report["repo"] == self.pull_request.repo
        assert report["pr"] == self.pull_request.number
        assert report["head"] == self.pull_request.head_sha
        assert report["head_committed_at"] == github_time(self.pull_request.head_commit_moment)
        assert report["timed_out"] is False

    def test_Given_the_reviewers_check_run_on_the_head_was_rate_limited__When_nothing_is_open__Then_it_prints_check_completed_with_the_check_runs_own_words_and_exits_1(
        self,
    ):
        check_runs = recorded_check_runs("neutral")
        self.pull_request.respond_check_runs(check_runs)

        completed = self._run()

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "check_completed"
        check_run = report["reviewers"][0]["check_run"]
        assert check_run["title"] == check_runs[0]["output"]["title"]
        assert check_run["summary"] == check_runs[0]["output"]["summary"]

    @pytest.mark.parametrize(
        "failing_call",
        [
            pytest.param("check_runs_args", id="the-scripts-own-call"),
            pytest.param("top_level_comments_args", id="a-call-read.py-makes"),
        ],
    )
    def test_When_gh_keeps_failing_on_a_call__Then_it_gives_up_after_the_allowed_polls_and_exits_2_with_ghs_error_on_stderr_and_nothing_on_stdout(
        self, failing_call: str
    ):
        error = self.faker.sentence()
        self.pull_request.respond_check_runs(recorded_check_runs("success"))
        failing_args = getattr(self.pull_request, failing_call)
        self.fake_gh.respond(args=failing_args, stderr=error, exit_code=1)

        completed = self._run(*_POLL_AT_ONCE)

        assert self.fake_gh.calls().count(failing_args) == MAX_CONSECUTIVE_FAILED_POLLS
        assert completed.returncode == _EXIT_NO_VERDICT
        assert error in completed.stderr
        assert "Traceback" not in completed.stderr
        assert completed.stdout == ""

    def test_Given_the_reviewers_check_run_on_the_head_is_in_progress__When_it_then_succeeds_with_nothing_open__Then_it_prints_reviewed(
        self,
    ):
        finished = recorded_check_runs("success")
        self.pull_request.respond_check_runs([in_progress(finished[0])], finished)

        completed = self._run(*_POLL_AT_ONCE)

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "reviewed"

    def test_Given_the_reviewers_check_run_on_the_head_never_finishes__When_the_deadline_passes__Then_it_prints_running_timed_out_naming_that_check_run_and_exits_1(
        self,
    ):
        self.pull_request.respond_check_runs([in_progress(recorded_check_runs("success")[0])])

        completed = self._run(*_POLL_AT_ONCE, "--deadline-minutes", "0")

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "running"
        assert report["timed_out"] is True
        assert report["waiting_on"] == [{"kind": "check_run", "reviewer": "coderabbitai"}]

    def test_Given_no_check_run_is_on_the_head_yet__When_one_appears_within_the_grace_window_and_succeeds__Then_it_prints_reviewed(
        self,
    ):
        self.pull_request.respond_check_runs([], recorded_check_runs("success"))

        completed = self._run(*_POLL_AT_ONCE)

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "reviewed"

    def test_Given_a_thread_is_open_and_no_check_run_is_on_the_head_yet__When_one_appears_within_the_grace_window__Then_the_verdict_carries_it_with_that_thread(
        self,
    ):
        thread_id = self.pull_request.add_inline_thread_of_coderabbits()
        self.pull_request.respond_check_runs([], recorded_check_runs("success"))

        completed = self._run(*_POLL_AT_ONCE)

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "flagged"
        assert [thread["id"] for thread in report["open_threads"]] == [thread_id]
        assert report["reviewers"][0]["check_run"]["conclusion"] == "success"

    def test_Given_a_thread_is_open_and_no_check_run_ever_appears_on_the_head__When_the_grace_window_ends__Then_it_prints_flagged_without_a_check_run(
        self,
    ):
        _ = self.pull_request.add_inline_thread_of_coderabbits()

        completed = self._run(*_POLL_AT_ONCE, "--grace-minutes", "0")

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "flagged"
        assert report["reviewers"][0]["check_run"] is None

    def test_Given_no_check_run_ever_appears_on_the_head__When_the_grace_window_ends_long_before_the_deadline__Then_it_prints_no_review_of_head_not_timed_out_and_exits_1(
        self,
    ):
        completed = self._run(*_POLL_AT_ONCE, "--grace-minutes", "0")

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "no_review_of_head"
        assert report["timed_out"] is False

    def test_Given_no_check_run_ever_appears_on_the_head_and_the_description_opts_out__When_the_grace_window_ends__Then_it_prints_ignored_and_exits_0(
        self,
    ):
        self.pull_request.description = f"{self.faker.paragraph()}\n\n@coderabbitai ignore\n"
        self.pull_request.respond_head(repo_path=self.pull_request.repo)

        completed = self._run(*_POLL_AT_ONCE, "--grace-minutes", "0")

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "ignored"

    def test_Given_the_grace_window_ran_out_while_a_check_run_was_in_progress__When_a_push_moves_the_head__Then_the_new_head_gets_a_grace_window_of_its_own(
        self,
    ):
        grace_seconds = 1
        longer_than_the_grace_window = str(grace_seconds * 1.1)
        finished = recorded_check_runs("success")
        self.pull_request.respond_check_runs([in_progress(finished[0])])
        self.pull_request.push_after_first_poll([], finished)

        completed = self._run(
            "--poll-seconds", longer_than_the_grace_window, "--grace-minutes", str(grace_seconds / 60)
        )

        assert completed.returncode == 0, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "reviewed"
        assert report["head"] == self.pull_request.head_sha

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_the_pull_request_has_no_description__Then_it_prints_reviewed(
        self,
    ):
        self.pull_request.description = None
        self.pull_request.respond_head(repo_path=self.pull_request.repo)
        self.pull_request.respond_check_runs(recorded_check_runs("success"))

        completed = self._run()

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "reviewed"

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_no_repo_is_given__Then_it_reports_on_the_repo_gh_finds_for_the_current_directory(
        self,
    ):
        # gh fills these in from the checkout it runs in
        self.pull_request.respond_head(repo_path="{owner}/{repo}")
        self.pull_request.respond_check_runs(recorded_check_runs("success"))

        completed = self._run_without_repo()

        assert completed.returncode == 0, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "reviewed"
        assert report["repo"] == self.pull_request.repo

    @pytest.mark.parametrize("token_name", [pytest.param(name, id=name) for name in _TOKEN_NAMES])
    def test_Given_the_environments_token_cannot_reach_the_repo__When_a_gh_login_is_stored__Then_that_login_is_used(
        self, token_name: str, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv(token_name, self.faker.password())
        self.fake_gh.work_only_with_stored_login()
        self.pull_request.respond_check_runs(recorded_check_runs("success"))

        completed = self._run()

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "reviewed"

    def test_Given_no_gh_login_is_stored__When_the_environment_holds_a_token__Then_that_token_is_used(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv(random.choice(_TOKEN_NAMES), self.faker.password())
        self.fake_gh.work_only_with_token()
        self.pull_request.respond_check_runs(recorded_check_runs("success"))

        completed = self._run()

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "reviewed"

    def test_Given_the_reviewer_posts_its_review_before_its_check_run_completes__When_the_script_gathers_a_verdict__Then_it_reads_the_check_runs_before_any_review_or_comment(
        self,
    ):
        self.pull_request.respond_check_runs(recorded_check_runs("success"))

        completed = self._run()

        assert completed.returncode == 0, completed.stderr
        calls = self.fake_gh.calls()
        where_a_review_can_show = [
            self.pull_request.reviews_args,
            self.pull_request.inline_comments_args,
            self.pull_request.top_level_comments_args,
        ]
        first_read_of_each = [calls.index(args) for args in where_a_review_can_show]
        assert calls.index(self.pull_request.check_runs_args) < min(first_read_of_each)

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_an_inline_thread_of_its_has_no_reply__Then_it_prints_flagged_listing_that_thread_and_exits_1(
        self,
    ):
        self.pull_request.respond_check_runs(recorded_check_runs("success"))
        thread_id = self.pull_request.add_inline_thread_of_coderabbits()

        completed = self._run()

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "flagged"
        assert [(thread["type"], thread["id"]) for thread in report["open_threads"]] == [("pulls/comments", thread_id)]

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_its_review_of_the_head_has_a_body_in_no_known_layout__Then_it_prints_flagged_listing_that_body(
        self,
    ):
        body = self.faker.paragraph()
        self.pull_request.respond_check_runs(recorded_check_runs("success"))
        review_id = self.pull_request.add_review_of_head(body=body)

        completed = self._run()

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "flagged"
        assert [(thread["type"], thread["id"], thread["body_text"]) for thread in report["open_threads"]] == [
            ("pulls/reviews", review_id, body)
        ]

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_the_current_user_gave_its_review_of_the_head_a_thumbs_up__Then_it_prints_check_completed(
        self,
    ):
        self.pull_request.respond_check_runs(recorded_check_runs("success"))
        _ = self.pull_request.add_review_of_head(body=self.faker.paragraph(), marked_read=True)

        completed = self._run()

        assert completed.returncode == 1, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "check_completed"

    @pytest.mark.parametrize(
        "reaction", [pytest.param("rocket", id="settled-with-a-rocket"), pytest.param(None, id="no-reaction")]
    )
    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_the_current_users_reply_ends_its_thread_and_it_is_not_answering__Then_it_prints_reviewed(
        self, reaction: str | None
    ):
        self.pull_request.respond_check_runs(recorded_check_runs("success"))
        thread_id = self.pull_request.add_inline_thread_of_coderabbits()
        _ = self.pull_request.add_reply_of_the_current_user(thread_id=thread_id, coderabbits_reaction=reaction)

        completed = self._run()

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "reviewed"

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_its_eyes_reaction_stays_on_the_current_users_reply_past_the_deadline__Then_it_prints_running_waiting_on_that_reply(
        self,
    ):
        self.pull_request.respond_check_runs(recorded_check_runs("success"))
        thread_id = self.pull_request.add_inline_thread_of_coderabbits()
        reply_url = self.pull_request.add_reply_of_the_current_user(thread_id=thread_id, coderabbits_reaction="eyes")

        completed = self._run("--deadline-minutes", "0")

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "running"
        assert report["timed_out"] is True
        assert report["waiting_on"] == [
            {
                "kind": "reviewer_answering",
                "reviewer": "coderabbitai",
                "thread_id": thread_id,
                "reply_url": reply_url,
            }
        ]

    def test_Given_the_reviewers_check_run_on_the_head_was_rate_limited__When_its_summary_comment_was_edited_after_the_head_commit__Then_newer_texts_holds_the_comments_text(
        self,
    ):
        body = self.faker.paragraph()
        self.pull_request.respond_check_runs(recorded_check_runs("neutral"))
        self.pull_request.add_summary_comment_of_coderabbits(
            body=body,
            created_at=self.pull_request.head_commit_moment - timedelta(seconds=1),
            updated_at=self.pull_request.head_commit_moment + timedelta(seconds=1),
        )

        completed = self._run()

        assert completed.returncode == 1, completed.stderr
        assert [text["body_text"] for text in json.loads(completed.stdout)["newer_texts"]] == [body]

    def test_Given_gh_failed_on_one_poll_fewer_than_allowed_before_a_good_one__When_it_fails_on_as_many_again_before_the_check_run_succeeds__Then_it_prints_reviewed(
        self,
    ):
        most_failures_in_a_row = MAX_CONSECUTIVE_FAILED_POLLS - 1
        finished = recorded_check_runs("success")
        self.pull_request.respond_check_runs([in_progress(finished[0])], finished)
        self.fake_gh.fail_before_responding(
            args=self.pull_request.check_runs_args,
            stderr=self.faker.sentence(),
            failures_before_each=[most_failures_in_a_row, most_failures_in_a_row],
        )

        completed = self._run(*_POLL_AT_ONCE)

        assert completed.returncode == 0, completed.stderr
        assert json.loads(completed.stdout)["verdict"] == "reviewed"

    def test_Given_the_grace_window_and_the_deadline_have_passed__When_gh_fails_on_a_call__Then_it_exits_2_with_ghs_error_without_trying_again(
        self,
    ):
        error = self.faker.sentence()
        self.fake_gh.respond(args=self.pull_request.pull_request_args, stderr=error, exit_code=1)

        completed = self._run(*_POLL_AT_ONCE, "--grace-minutes", "0", "--deadline-minutes", "0")

        assert completed.returncode == _EXIT_NO_VERDICT
        assert error in completed.stderr
        assert self.fake_gh.calls() == [self.pull_request.pull_request_args]

    def test_Given_the_time_limits_end_before_the_next_poll_is_due__When_gh_fails_on_a_call__Then_it_looks_once_more_as_they_end(
        self,
    ):
        limit_minutes = str(1 / 60)
        longer_than_the_test_may_take = "600"
        self.fake_gh.respond(args=self.pull_request.pull_request_args, stderr=self.faker.sentence(), exit_code=1)

        completed = self._run(
            "--poll-seconds", longer_than_the_test_may_take, "--grace-minutes", "0", "--deadline-minutes", limit_minutes
        )

        assert completed.returncode == _EXIT_NO_VERDICT
        assert self.fake_gh.calls() == [self.pull_request.pull_request_args] * 2

    def test_When_github_does_not_find_the_pull_request__Then_it_exits_2_with_ghs_error_after_the_first_poll(self):
        error = "gh: Not Found (HTTP 404)"
        self.fake_gh.respond(args=self.pull_request.pull_request_args, stderr=error, exit_code=1)

        completed = self._run(*_POLL_AT_ONCE)

        assert completed.returncode == _EXIT_NO_VERDICT
        assert error in completed.stderr
        assert completed.stdout == ""
        assert self.fake_gh.calls() == [self.pull_request.pull_request_args]

    def test_Given_the_reviewer_passed_the_head__When_a_push_moves_the_head_while_the_script_reads__Then_the_verdict_is_about_the_new_head(
        self,
    ):
        self.pull_request.respond_check_runs(recorded_check_runs("success"))
        self.pull_request.push_during_first_poll(recorded_check_runs("neutral"))

        completed = self._run(*_POLL_AT_ONCE)

        assert completed.returncode == 1, completed.stderr
        report = json.loads(completed.stdout)
        assert report["verdict"] == "check_completed"
        assert report["head"] == self.pull_request.head_sha


class TestRunWithin:
    """Tests for run_within directly.

    Through the script, a call that hangs takes its whole time limit, several times over.
    """

    def test_When_the_command_outlasts_the_limit__Then_the_error_names_the_command_and_the_limit(self):
        timeout_seconds = 0.1
        command_that_outlasts_it = [sys.executable, "-c", "import time; time.sleep(60)"]

        with pytest.raises(CallFailedError, match=rf"time\.sleep.*timed out after {timeout_seconds} seconds"):
            _ = run_within(command_that_outlasts_it, timeout_seconds=timeout_seconds, env=dict(os.environ))
