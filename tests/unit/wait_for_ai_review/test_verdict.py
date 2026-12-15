import json
import random
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from faker import Faker
from wait_for_ai_review import REVIEWER_APP_SLUG
from wait_for_ai_review import CheckRun
from wait_for_ai_review import PullRequest
from wait_for_ai_review import Reply
from wait_for_ai_review import ReplyReaction
from wait_for_ai_review import Review
from wait_for_ai_review import Thread
from wait_for_ai_review import ToRead
from wait_for_ai_review import Verdict
from wait_for_ai_review import VerdictResult
from wait_for_ai_review import compute_verdict
from wait_for_ai_review import report_json

from .helpers import CODERABBIT_LOGIN
from .helpers import github_time
from .helpers import in_progress
from .helpers import recorded_check_runs

_THREAD_TYPES = ("pulls/comments", "issues/comments", "pulls/reviews")
_GITHUB_TIME_RESOLUTION = timedelta(seconds=1)
_CONCLUSIONS_NEVER_RECORDED = ("action_required", "failure", "stale", "timed_out")


class TestComputeVerdict:
    """Tests for compute_verdict directly.

    The task runs it on what it gathers from GitHub. Feeding it check runs GitHub recorded pins each verdict on real
    payloads, without faking every gh call the gathering makes; the task's own tests cover that wiring.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker):
        self.faker = faker
        self.head_commit_moment = faker.date_time(tzinfo=UTC)

    def _pull_request(self, *, head_sha: str | None = None, description: str | None = None) -> PullRequest:
        return PullRequest(
            repo=f"{self.faker.user_name()}/{self.faker.slug()}",
            number=self.faker.random_int(),
            description=self.faker.paragraph() if description is None else description,
            head_sha=self.faker.sha1() if head_sha is None else head_sha,
            head_committed_at=github_time(self.head_commit_moment),
        )

    def _review(self, *, commit_id: str, login: str) -> Review:
        return {"user": {"login": login}, "commit_id": commit_id}

    def _review_by_a_deleted_account(self, *, commit_id: str) -> Review:
        return {"user": None, "commit_id": commit_id}

    def _thread(
        self,
        *,
        is_open: bool,
        replies: list[Reply] | None = None,
        settled_by_reaction: ReplyReaction | None = None,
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
            "created_at": github_time(self.faker.date_time(tzinfo=UTC)),
            "updated_at": github_time(self.faker.date_time(tzinfo=UTC)),
            "open": is_open,
            "replies": [] if replies is None else replies,
            "settled_by_reaction": settled_by_reaction,
            "reviewer_answering": reviewer_answering,
            "to_read": to_read,
        }

    def _reviewers_comment(self, *, updated_at: datetime) -> Thread:
        return {
            **self._thread(is_open=False),
            "type": "issues/comments",
            "author": CODERABBIT_LOGIN,
            "created_at": github_time(self.head_commit_moment - _GITHUB_TIME_RESOLUTION),
            "updated_at": github_time(updated_at),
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
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.REVIEWED
        assert result.opted_out is False

    def test_Given_the_reviewers_check_run_on_the_head_succeeded_under_a_title_never_recorded__When_no_thread_is_open_and_it_left_no_review_on_the_head__Then_reviewed(
        self,
    ):
        recorded = recorded_check_runs("success")[0]
        check_runs: list[CheckRun] = [{**recorded, "output": {**recorded["output"], "title": self.faker.sentence()}}]
        head_sha = recorded["head_sha"]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_left_a_review_on_the_head__Then_check_completed(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviews = [self._review(commit_id=head_sha, login=CODERABBIT_LOGIN)]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=reviews,
            threads=[],
        )

        assert result.verdict == Verdict.CHECK_COMPLETED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_its_only_review_is_of_an_older_commit__Then_reviewed(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviews = [self._review(commit_id=self.faker.sha1(), login=CODERABBIT_LOGIN)]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=reviews,
            threads=[],
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_a_thread_is_open__Then_flagged_listing_that_thread(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        open_thread = self._thread(is_open=True)
        threads = [self._thread(is_open=False), open_thread]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=threads,
        )

        assert result.verdict == Verdict.FLAGGED
        assert [t["id"] for t in result.open_threads] == [open_thread["id"]]

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_a_persons_thread_is_open_with_their_reply_last__Then_flagged_listing_it_with_its_author_and_that_reply(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        person = self.faker.user_name()
        their_reply = self._reply(author=person)
        thread: Thread = {
            **self._thread(is_open=True, replies=[self._reply(author=self.faker.user_name()), their_reply]),
            "author": person,
            "author_is_bot": False,
        }

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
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
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        thread = self._thread(is_open=True)

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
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
        check_runs = recorded_check_runs(conclusion)
        check_run = check_runs[0]
        head_sha = check_run["head_sha"]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=[],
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
        recorded = recorded_check_runs("success")[0]
        check_runs: list[CheckRun] = [{**recorded, "conclusion": random.choice(_CONCLUSIONS_NEVER_RECORDED)}]
        head_sha = recorded["head_sha"]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.CHECK_COMPLETED

    def test_Given_the_reviewers_check_run_on_the_head_was_rate_limited__When_a_thread_is_open__Then_flagged(self):
        check_runs = recorded_check_runs("neutral")
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=[self._thread(is_open=True)],
        )

        assert result.verdict == Verdict.FLAGGED

    def test_Given_the_reviewers_check_run_on_the_head_is_in_progress__When_no_thread_is_open__Then_running_waiting_on_that_check_run(
        self,
    ):
        check_runs = [in_progress(recorded_check_runs("success")[0])]
        head_sha = check_runs[0]["head_sha"]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.RUNNING
        assert result.waiting_on == [{"kind": "check_run", "reviewer": REVIEWER_APP_SLUG}]

    def test_Given_the_reviewers_check_run_on_the_head_is_in_progress__When_a_thread_is_open__Then_running_listing_that_thread(
        self,
    ):
        check_runs = [in_progress(recorded_check_runs("success")[0])]
        head_sha = check_runs[0]["head_sha"]
        open_thread = self._thread(is_open=True)

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[],
            threads=[open_thread],
        )

        assert result.verdict == Verdict.RUNNING
        assert [t["id"] for t in result.open_threads] == [open_thread["id"]]

    def test_When_no_check_run_is_on_the_head__Then_no_review_of_head_with_no_check_run_for_the_reviewer(self):
        result = compute_verdict(
            pull_request=self._pull_request(),
            check_runs=[],
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.NO_REVIEW_OF_HEAD
        assert result.reviewers == [{"slug": REVIEWER_APP_SLUG, "check_run": None}]

    def test_Given_no_check_run_is_on_the_head__When_a_thread_is_open__Then_flagged(self):
        result = compute_verdict(
            pull_request=self._pull_request(),
            check_runs=[],
            reviews=[],
            threads=[self._thread(is_open=True)],
        )

        assert result.verdict == Verdict.FLAGGED

    def test_When_the_only_check_run_on_the_head_is_another_apps__Then_no_review_of_head(self):
        recorded = recorded_check_runs("success")[0]
        other_apps_run: CheckRun = {**recorded, "app": {**recorded["app"], "slug": self.faker.slug()}}
        head_sha = other_apps_run["head_sha"]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=[other_apps_run],
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.NO_REVIEW_OF_HEAD

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_only_an_account_since_deleted_left_a_review_on_the_head__Then_reviewed(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviews = [self._review_by_a_deleted_account(commit_id=head_sha)]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha), check_runs=check_runs, reviews=reviews, threads=[]
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_only_someone_else_left_a_review_on_the_head__Then_reviewed(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviews = [self._review(commit_id=head_sha, login=self.faker.user_name())]

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=reviews,
            threads=[],
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_no_check_run_is_on_the_head__When_the_description_opts_out__Then_ignored(self):
        pr_description = f"{self.faker.paragraph()}\n\n@coderabbitai ignore\n"

        result = compute_verdict(
            pull_request=self._pull_request(description=pr_description),
            check_runs=[],
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.IGNORED

    @pytest.mark.parametrize(
        "opt_out",
        [
            pytest.param("@CodeRabbitAI Ignore", id="other-capitals"),
            pytest.param("@coderabbitai  ignore", id="more-than-one-space"),
        ],
    )
    def test_Given_no_check_run_is_on_the_head__When_the_description_opts_out_in_another_spelling__Then_ignored(
        self, opt_out: str
    ):
        result = compute_verdict(
            pull_request=self._pull_request(description=f"{self.faker.paragraph()}\n\n{opt_out}\n"),
            check_runs=[],
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.IGNORED

    def test_Given_no_check_run_is_on_the_head__When_the_description_only_has_a_longer_word_starting_with_the_opt_out__Then_no_review_of_head(
        self,
    ):
        result = compute_verdict(
            pull_request=self._pull_request(description="This PR changes what @coderabbitai ignored before."),
            check_runs=[],
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.NO_REVIEW_OF_HEAD

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_the_description_opts_out__Then_reviewed_and_opted_out(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        pr_description = f"{self.faker.paragraph()}\n\n@coderabbitai ignore\n"

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha, description=pr_description),
            check_runs=check_runs,
            reviews=[],
            threads=[],
        )

        assert result.verdict == Verdict.REVIEWED
        assert result.opted_out is True

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_is_still_answering_the_users_reply_in_a_thread__Then_running_waiting_on_that_reply(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        users_reply = self._reply(author=self.faker.user_name())
        answering: ReplyReaction = {
            "reply_id": users_reply["id"],
            "reactor": CODERABBIT_LOGIN,
            "content": "eyes",
            "created_at": self.faker.iso8601(),
        }
        thread = self._thread(is_open=False, replies=[users_reply], reviewer_answering=answering)

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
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

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_settled_the_users_reply_after_announcing_an_answer_to_it__Then_reviewed(
        self,
    ):
        check_runs = recorded_check_runs("success")
        users_reply = self._reply(author=self.faker.user_name())
        announcing: ReplyReaction = {
            "reply_id": users_reply["id"],
            "reactor": CODERABBIT_LOGIN,
            "content": "eyes",
            "created_at": self.faker.iso8601(),
        }
        thread = self._thread(
            is_open=False,
            replies=[users_reply],
            settled_by_reaction={**announcing, "content": "rocket"},
            reviewer_answering=announcing,
        )

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=check_runs[0]["head_sha"]),
            check_runs=check_runs,
            reviews=[],
            threads=[thread],
        )

        assert result.verdict == Verdict.REVIEWED

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_replied_after_the_user_in_a_thread_now_resolved__Then_reviewed_listing_that_reply_to_read(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        reviewers_reply = self._reply(author=CODERABBIT_LOGIN)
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
            pull_request=self._pull_request(head_sha=head_sha),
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
                "author": CODERABBIT_LOGIN,
                "body_text": reviewers_reply["body_text"],
                "created_at": reviewers_reply["created_at"],
            }
        ]

    def test_When_the_reviewers_comment_from_before_the_head_commit_was_edited_after_it__Then_newer_texts_lists_it_with_its_text(
        self,
    ):
        comment = self._reviewers_comment(updated_at=self.head_commit_moment + _GITHUB_TIME_RESOLUTION)

        result = compute_verdict(
            pull_request=self._pull_request(),
            check_runs=[],
            reviews=[],
            threads=[comment],
        )

        assert result.newer_texts == [
            {
                "id": comment["id"],
                "type": "issues/comments",
                "url": comment["url"],
                "author": CODERABBIT_LOGIN,
                "body_text": comment["body_text"],
                "created_at": comment["created_at"],
                "updated_at": comment["updated_at"],
            }
        ]

    def test_Given_the_reviewer_edited_one_comment_after_the_head_commit__When_it_last_changed_another_at_the_commits_own_second__Then_newer_texts_lists_only_the_first(
        self,
    ):
        newer = self._reviewers_comment(updated_at=self.head_commit_moment + _GITHUB_TIME_RESOLUTION)
        not_newer = self._reviewers_comment(updated_at=self.head_commit_moment)

        result = compute_verdict(
            pull_request=self._pull_request(),
            check_runs=[],
            reviews=[],
            threads=[not_newer, newer],
        )

        assert [text["id"] for text in result.newer_texts] == [newer["id"]]

    def test_Given_the_reviewer_edited_its_comment_after_the_head_commit__When_someone_else_also_commented_after_it__Then_newer_texts_lists_only_the_reviewers(
        self,
    ):
        after_the_head_commit = self.head_commit_moment + _GITHUB_TIME_RESOLUTION
        reviewers = self._reviewers_comment(updated_at=after_the_head_commit)
        someone_elses: Thread = {
            **self._reviewers_comment(updated_at=after_the_head_commit),
            "author": self.faker.user_name(),
        }

        result = compute_verdict(
            pull_request=self._pull_request(),
            check_runs=[],
            reviews=[],
            threads=[someone_elses, reviewers],
        )

        assert [text["id"] for text in result.newer_texts] == [reviewers["id"]]

    def test_Given_the_reviewers_check_run_on_the_head_succeeded__When_it_left_a_review_body_and_an_inline_thread_after_the_head_commit__Then_check_completed_and_newer_texts_lists_only_the_body(
        self,
    ):
        check_runs = recorded_check_runs("success")
        head_sha = check_runs[0]["head_sha"]
        after_the_head_commit = self.head_commit_moment + _GITHUB_TIME_RESOLUTION
        review_body: Thread = {**self._reviewers_comment(updated_at=after_the_head_commit), "type": "pulls/reviews"}
        inline_thread: Thread = {**self._reviewers_comment(updated_at=after_the_head_commit), "type": "pulls/comments"}

        result = compute_verdict(
            pull_request=self._pull_request(head_sha=head_sha),
            check_runs=check_runs,
            reviews=[self._review(commit_id=head_sha, login=CODERABBIT_LOGIN)],
            threads=[inline_thread, review_body],
        )

        assert result.verdict == Verdict.CHECK_COMPLETED
        assert [text["id"] for text in result.newer_texts] == [review_body["id"]]


class TestReportJson:
    """Tests for report_json directly.

    The task prints what it returns, for an agent to parse. The task's own tests run the script as a subprocess, where
    each case needs a whole faked PR, so the shape is pinned here.
    """

    def test_When_the_verdict_has_nothing_to_list__Then_it_is_one_line_holding_every_key(self, faker: Faker):
        repo = f"{faker.user_name()}/{faker.slug()}"
        pr_number = faker.random_int()
        head_sha = faker.sha1()
        head_committed_at = github_time(faker.date_time(tzinfo=UTC))
        timed_out = faker.pybool()
        result = VerdictResult(
            verdict=random.choice(list(Verdict)),
            opted_out=faker.pybool(),
            waiting_on=[],
            reviewers=[],
            open_threads=[],
            to_read=[],
            newer_texts=[],
        )

        report = report_json(
            pull_request=PullRequest(
                repo=repo,
                number=pr_number,
                description=faker.paragraph(),
                head_sha=head_sha,
                head_committed_at=head_committed_at,
            ),
            timed_out=timed_out,
            result=result,
        )

        assert json.loads(report) == {
            "verdict": result.verdict.value,
            "repo": repo,
            "pr": pr_number,
            "head": head_sha,
            "head_committed_at": head_committed_at,
            "opted_out": result.opted_out,
            "timed_out": timed_out,
            "waiting_on": [],
            "reviewers": [],
            "open_threads": [],
            "to_read": [],
            "newer_texts": [],
        }
        assert report.splitlines() == [report]
