import json
import random
from pathlib import Path

import pytest
from faker import Faker
from pydantic import TypeAdapter
from wait_for_ai_review import REVIEWER_APP_SLUG
from wait_for_ai_review import CheckRun
from wait_for_ai_review import Reply
from wait_for_ai_review import ReplyReaction
from wait_for_ai_review import Review
from wait_for_ai_review import Thread
from wait_for_ai_review import ToRead
from wait_for_ai_review import Verdict
from wait_for_ai_review import compute_verdict

_CHECK_RUNS_DIR = Path(__file__).parent / "__recorded_responses__" / "check_runs"
_CODERABBIT_LOGIN = "coderabbitai[bot]"
_THREAD_TYPES = ("pulls/comments", "issues/comments", "pulls/reviews")
_CONCLUSIONS_NEVER_RECORDED = ("action_required", "failure", "stale", "timed_out")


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

    def _thread(
        self,
        *,
        is_open: bool,
        replies: list[Reply] | None = None,
        reviewer_answering: ReplyReaction | None = None,
        to_read: ToRead | None = None,
    ) -> Thread:
        return {
            "id": self.faker.random_int(),
            "type": random.choice(_THREAD_TYPES),
            "url": self.faker.url(),
            "author": self.faker.user_name(),
            "author_is_bot": self.faker.pybool(),
            "body_text": self.faker.paragraph(),
            "created_at": self.faker.iso8601(),
            "open": is_open,
            "replies": [] if replies is None else replies,
            "reviewer_answering": reviewer_answering,
            "to_read": to_read,
        }

    def _reply(self, *, author: str) -> Reply:
        return {
            "id": self.faker.random_int(),
            "url": self.faker.url(),
            "author": author,
            "body_text": self.faker.paragraph(),
            "created_at": self.faker.iso8601(),
        }

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_no_thread_is_open_and_it_left_no_review_on_the_head__Then_reviewed_and_not_opted_out(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.REVIEWED
        assert result.opted_out is False

    def test_Given_the_reviewers_check_run_on_the_head_succeeded_under_a_title_never_recorded__When_no_thread_is_open_and_it_left_no_review_on_the_head__Then_reviewed(
        self,
    ):
        recorded = _recorded_check_runs("success")[0]
        check_runs: list[CheckRun] = [{**recorded, "output": {**recorded["output"], "title": self.faker.sentence()}}]
        head_sha = recorded["head_sha"]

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

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_a_persons_thread_is_open_with_their_reply_last__Then_flagged_listing_it_with_its_author_and_that_reply(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        person = self.faker.user_name()
        their_reply = self._reply(author=person)
        thread: Thread = {
            **self._thread(is_open=True, replies=[self._reply(author=self.faker.user_name()), their_reply]),
            "author": person,
            "author_is_bot": False,
        }

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=[thread],
        )

        assert result.verdict == Verdict.FLAGGED
        assert result.open_threads == [
            {
                "id": thread["id"],
                "type": thread["type"],
                "url": thread["url"],
                "author": person,
                "author_is_bot": False,
                "body_text": thread["body_text"],
                "last_comment": {
                    "author": person,
                    "body_text": their_reply["body_text"],
                    "created_at": their_reply["created_at"],
                },
            }
        ]

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_a_thread_with_no_reply_is_open__Then_flagged_with_its_own_comment_as_the_last(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        thread = self._thread(is_open=True)

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=[thread],
        )

        assert result.verdict == Verdict.FLAGGED
        assert [t["last_comment"] for t in result.open_threads] == [
            {"author": thread["author"], "body_text": thread["body_text"], "created_at": thread["created_at"]}
        ]

    @pytest.mark.parametrize(
        "conclusion",
        [
            pytest.param("neutral", id="rate-limited"),
            pytest.param("skipped", id="paused"),
            pytest.param("cancelled", id="head-commit-changed"),
        ],
    )
    def test_Given_the_reviewers_check_run_on_the_head_ended_without_a_review__When_no_thread_is_open__Then_check_completed_carrying_the_check_run(
        self, conclusion: str
    ):
        check_runs = _recorded_check_runs(conclusion)
        check_run = check_runs[0]
        head_sha = check_run["head_sha"]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.CHECK_COMPLETED
        assert result.reviewers == [
            {
                "slug": REVIEWER_APP_SLUG,
                "check_run": {
                    "status": check_run["status"],
                    "conclusion": check_run["conclusion"],
                    "title": check_run["output"]["title"],
                    "summary": check_run["output"]["summary"],
                    "url": check_run["html_url"],
                    "started_at": check_run["started_at"],
                    "completed_at": check_run["completed_at"],
                },
            }
        ]

    def test_Given_the_reviewers_check_run_on_the_head_ended_with_a_conclusion_never_recorded__When_no_thread_is_open__Then_check_completed(
        self,
    ):
        recorded = _recorded_check_runs("success")[0]
        check_runs: list[CheckRun] = [{**recorded, "conclusion": random.choice(_CONCLUSIONS_NEVER_RECORDED)}]
        head_sha = recorded["head_sha"]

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

    def test_Given_the_reviewers_check_run_on_the_head_is_in_progress__When_no_thread_is_open__Then_running_waiting_on_that_check_run(
        self,
    ):
        check_runs = [_in_progress(_recorded_check_runs("success")[0])]
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.RUNNING
        assert result.waiting_on == [{"kind": "check_run", "reviewer": REVIEWER_APP_SLUG}]

    def test_Given_the_reviewers_check_run_on_the_head_is_in_progress__When_a_thread_is_open__Then_running_listing_that_thread(
        self,
    ):
        check_runs = [_in_progress(_recorded_check_runs("success")[0])]
        head_sha = check_runs[0]["head_sha"]
        open_thread = self._thread(is_open=True)

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=[open_thread],
        )

        assert result.verdict == Verdict.RUNNING
        assert [t["id"] for t in result.open_threads] == [open_thread["id"]]

    def test_When_no_check_run_is_on_the_head__Then_no_review_of_head_with_no_check_run_for_the_reviewer(self):
        head_sha = self.faker.sha1()

        result = compute_verdict(
            head_sha=head_sha, pr_description=self.faker.paragraph(), check_runs=[], reviews=[], threads=[]
        )

        assert result.verdict == Verdict.NO_REVIEW_OF_HEAD
        assert result.reviewers == [{"slug": REVIEWER_APP_SLUG, "check_run": None}]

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

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_the_description_opts_out__Then_reviewed_and_opted_out(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        pr_description = f"{self.faker.paragraph()}\n\n@coderabbitai ignore\n"

        result = compute_verdict(
            head_sha=head_sha, pr_description=pr_description, check_runs=check_runs, reviews=[], threads=[]
        )

        assert result.verdict == Verdict.REVIEWED
        assert result.opted_out is True

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_is_still_answering_the_users_reply_in_a_thread__Then_running_waiting_on_that_reply(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        users_reply = self._reply(author=self.faker.user_name())
        answering: ReplyReaction = {
            "reply_id": users_reply["id"],
            "reactor": _CODERABBIT_LOGIN,
            "content": "eyes",
            "created_at": self.faker.iso8601(),
        }
        thread = self._thread(is_open=False, replies=[users_reply], reviewer_answering=answering)

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=[thread],
        )

        assert result.verdict == Verdict.RUNNING
        assert result.waiting_on == [
            {
                "kind": "reviewer_answering",
                "reviewer": REVIEWER_APP_SLUG,
                "thread_id": thread["id"],
                "reply_url": users_reply["url"],
            }
        ]

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_replied_after_the_user_in_a_thread_now_resolved__Then_reviewed_listing_that_reply_to_read(
        self,
    ):
        check_runs = _recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviewers_reply = self._reply(author=_CODERABBIT_LOGIN)
        to_read: ToRead = {
            "id": reviewers_reply["id"],
            "url": reviewers_reply["url"],
            "author": reviewers_reply["author"],
            "created_at": reviewers_reply["created_at"],
        }
        thread = self._thread(
            is_open=False, replies=[self._reply(author=self.faker.user_name()), reviewers_reply], to_read=to_read
        )

        result = compute_verdict(
            head_sha=head_sha,
            pr_description=self.faker.paragraph(),
            check_runs=check_runs,
            reviews=[],
            threads=[thread],
        )

        assert result.verdict == Verdict.REVIEWED
        assert result.to_read == [
            {
                "thread_id": thread["id"],
                "url": reviewers_reply["url"],
                "reply_id": reviewers_reply["id"],
                "author": _CODERABBIT_LOGIN,
                "body_text": reviewers_reply["body_text"],
                "created_at": reviewers_reply["created_at"],
            }
        ]
