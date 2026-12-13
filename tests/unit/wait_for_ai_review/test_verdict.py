import json
from pathlib import Path

import pytest
from faker import Faker
from pydantic import TypeAdapter
from wait_for_ai_review import CheckRun
from wait_for_ai_review import ReplyReaction
from wait_for_ai_review import Review
from wait_for_ai_review import Thread
from wait_for_ai_review import Verdict
from wait_for_ai_review import compute_verdict

_CHECK_RUNS_DIR = Path(__file__).parent / "check_runs"
_CODERABBIT_LOGIN = "coderabbitai[bot]"


def _recorded_check_runs(conclusion: str) -> list[CheckRun]:
    """Return the CodeRabbit check runs GitHub returned for a commit whose run ended with `conclusion`.

    Each file is GitHub's check-runs response for one commit of a copier-base-template PR, filtered to CodeRabbit's
    check, whose run on that commit ended with the conclusion the file is named for. Which PR and commit is arbitrary;
    the scope token in the links to CodeRabbit's site is redacted.
    """
    recorded = json.loads((_CHECK_RUNS_DIR / f"{conclusion}.json").read_text())
    return TypeAdapter(list[CheckRun]).validate_python(recorded["check_runs"])


def _in_progress(check_run: CheckRun) -> CheckRun:
    """Return a recorded check run as GitHub reports it while the run is still going: in progress, no conclusion yet."""
    return {**check_run, "status": "in_progress", "conclusion": None}


class TestComputeVerdict:
    """Tests for compute_verdict directly.

    The task runs it on what it gathers from GitHub. Feeding it check runs GitHub recorded pins each verdict on real
    payloads, without faking every gh call the gathering makes; the task's own tests cover that wiring.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker):
        self.faker = faker

    def _review(self, *, commit_id: str, login: str) -> Review:
        return {"user": {"login": login}, "commit_id": commit_id}

    def _thread(self, *, is_open: bool, reviewer_answering: ReplyReaction | None = None) -> Thread:
        return {
            "id": self.faker.random_int(),
            "author": self.faker.user_name(),
            "body_text": self.faker.paragraph(),
            "open": is_open,
            "reviewer_answering": reviewer_answering,
        }

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_no_thread_is_open_and_it_left_no_review_on_the_head__Then_reviewed(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_left_a_review_on_the_head__Then_check_completed(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviews = [self._review(commit_id=head_sha, login=_CODERABBIT_LOGIN)]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=reviews, threads=[]
        )

        assert result.verdict == Verdict.CHECK_COMPLETED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_its_only_review_is_of_an_older_commit__Then_reviewed(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviews = [self._review(commit_id=self.faker.sha1(), login=_CODERABBIT_LOGIN)]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=reviews, threads=[]
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_a_thread_is_open__Then_flagged_listing_that_thread(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        open_thread = self._thread(is_open=True)
        threads = [self._thread(is_open=False), open_thread]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=[], threads=threads
        )

        assert result.verdict == Verdict.FLAGGED
        assert [t["id"] for t in result.open_threads] == [open_thread["id"]]

    def test_Given_the_reviewers_check_run_on_the_head_was_rate_limited__When_no_thread_is_open__Then_check_completed(
        self,
    ):
        check_runs = _recorded_check_runs("neutral")
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.CHECK_COMPLETED

    def test_Given_the_reviewers_check_run_on_the_head_was_rate_limited__When_a_thread_is_open__Then_flagged(self):
        check_runs = _recorded_check_runs("neutral")
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=[self._thread(is_open=True)],
        )

        assert result.verdict == Verdict.FLAGGED

    def test_Given_the_reviewers_check_run_on_the_head_is_in_progress__When_no_thread_is_open__Then_running(self):
        check_runs = [_in_progress(_recorded_check_runs("success")[0])]
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.RUNNING

    def test_Given_the_reviewers_check_run_on_the_head_is_in_progress__When_a_thread_is_open__Then_running(self):
        check_runs = [_in_progress(_recorded_check_runs("success")[0])]
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=[self._thread(is_open=True)],
        )

        assert result.verdict == Verdict.RUNNING

    def test_When_no_check_run_is_on_the_head__Then_no_review_of_head(self):
        head_sha = self.faker.sha1()

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=[], reviews=[], threads=[]
        )

        assert result.verdict == Verdict.NO_REVIEW_OF_HEAD

    def test_Given_no_check_run_is_on_the_head__When_a_thread_is_open__Then_flagged(self):
        head_sha = self.faker.sha1()

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=[],
            reviews=[],
            threads=[self._thread(is_open=True)],
        )

        assert result.verdict == Verdict.FLAGGED

    def test_When_the_only_check_run_on_the_head_is_another_apps__Then_no_review_of_head(self):
        recorded = _recorded_check_runs("success")[0]
        other_apps_run: CheckRun = {**recorded, "app": {**recorded["app"], "slug": self.faker.slug()}}
        head_sha = other_apps_run["head_sha"]

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=[other_apps_run],
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.NO_REVIEW_OF_HEAD

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_only_someone_else_left_a_review_on_the_head__Then_reviewed(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviews = [self._review(commit_id=head_sha, login=self.faker.user_name())]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=reviews, threads=[]
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_no_check_run_is_on_the_head__When_the_description_opts_out__Then_ignored(self):
        head_sha = self.faker.sha1()
        pr_description = f"{self.faker.paragraph()}\n\n@coderabbitai ignore\n"

        result = compute_verdict(
            head_sha=head_sha, pr_description=pr_description, check_runs=[], reviews=[], threads=[]
        )

        assert result.verdict == Verdict.IGNORED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_the_description_opts_out__Then_reviewed(self):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        pr_description = f"{self.faker.paragraph()}\n\n@coderabbitai ignore\n"

        result = compute_verdict(
            head_sha=head_sha, pr_description=pr_description, check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_is_still_answering_the_users_reply_in_a_thread__Then_running(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        answering: ReplyReaction = {
            "reply_id": self.faker.random_int(),
            "reactor": _CODERABBIT_LOGIN,
            "content": "eyes",
            "created_at": self.faker.iso8601(),
        }
        threads = [self._thread(is_open=False, reviewer_answering=answering)]

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=threads,
        )

        assert result.verdict == Verdict.RUNNING
