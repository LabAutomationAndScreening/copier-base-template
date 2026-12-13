# /// script
# requires-python = ">=3.12"
# ///
from dataclasses import dataclass
from dataclasses import field
from enum import StrEnum
from typing import TypedDict

REVIEWER_APP_SLUG = "coderabbitai"
REVIEWER_OPT_OUT = "@coderabbitai ignore"


class Verdict(StrEnum):
    REVIEWED = "reviewed"
    CHECK_COMPLETED = "check_completed"
    FLAGGED = "flagged"
    RUNNING = "running"
    NO_REVIEW_OF_HEAD = "no_review_of_head"
    IGNORED = "ignored"


class CheckRunApp(TypedDict):
    slug: str


class CheckRun(TypedDict):
    """A check run as GitHub's REST API lists it for a commit, with the fields the verdict reads."""

    head_sha: str
    status: str
    conclusion: str | None
    app: CheckRunApp


class ReviewUser(TypedDict):
    login: str


class Review(TypedDict):
    """A pull request review as GitHub's REST API lists it, with the fields the verdict reads."""

    user: ReviewUser
    commit_id: str


class ReplyReaction(TypedDict):
    reply_id: int
    reactor: str
    content: str
    created_at: str


class Thread(TypedDict):
    """A thread or comment as pr-comments' read.py lists it, with the fields the verdict reads."""

    id: int
    author: str
    body_text: str
    open: bool
    reviewer_answering: ReplyReaction | None


@dataclass(frozen=True, kw_only=True)
class VerdictResult:
    verdict: Verdict
    open_threads: list[Thread] = field(default_factory=list[Thread])


def _reviewer_run(check_runs: list[CheckRun]) -> CheckRun | None:
    for run in check_runs:
        if run["app"]["slug"] == REVIEWER_APP_SLUG:
            return run
    return None


def _still_reviewing(*, reviewer_run: CheckRun | None, threads: list[Thread]) -> bool:
    if reviewer_run is not None:
        if reviewer_run["status"] != "completed":
            return True
    for thread in threads:
        if thread["reviewer_answering"] is not None:
            return True
    return False


def _open_threads(threads: list[Thread]) -> list[Thread]:
    return [thread for thread in threads if thread["open"]]


def _left_a_review_on_the_head(*, reviews: list[Review], head_sha: str) -> bool:
    for review in reviews:
        if review["user"]["login"] != f"{REVIEWER_APP_SLUG}[bot]":
            continue
        if review["commit_id"] == head_sha:
            return True
    return False


def _reviewed(*, reviewer_run: CheckRun, reviews: list[Review], head_sha: str) -> bool:
    if reviewer_run["conclusion"] != "success":
        return False
    if _left_a_review_on_the_head(reviews=reviews, head_sha=head_sha):
        return False
    return True


def compute_verdict(
    *,
    head_sha: str,
    pr_description: str,
    check_runs: list[CheckRun],
    reviews: list[Review],
    threads: list[Thread],
) -> VerdictResult:
    reviewer_run = _reviewer_run(check_runs)
    if _still_reviewing(reviewer_run=reviewer_run, threads=threads):
        return VerdictResult(verdict=Verdict.RUNNING)
    open_threads = _open_threads(threads)
    if len(open_threads) > 0:
        return VerdictResult(verdict=Verdict.FLAGGED, open_threads=open_threads)
    if reviewer_run is None:
        if REVIEWER_OPT_OUT in pr_description:
            return VerdictResult(verdict=Verdict.IGNORED)
        return VerdictResult(verdict=Verdict.NO_REVIEW_OF_HEAD)
    if _reviewed(reviewer_run=reviewer_run, reviews=reviews, head_sha=head_sha):
        return VerdictResult(verdict=Verdict.REVIEWED)
    return VerdictResult(verdict=Verdict.CHECK_COMPLETED)
