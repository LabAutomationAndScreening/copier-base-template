# /// script
# requires-python = ">=3.12"
# ///
import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal
from typing import TypedDict

REVIEWER_APP_SLUG = "coderabbitai"
# GitHub names an app's bot account after the app
_REVIEWER_LOGIN = f"{REVIEWER_APP_SLUG}[bot]"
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


class CheckRunOutput(TypedDict):
    title: str | None
    summary: str | None


class CheckRun(TypedDict):
    """A check run as GitHub's REST API lists it for a commit, with the fields the verdict reads."""

    head_sha: str
    status: str
    conclusion: str | None
    app: CheckRunApp
    output: CheckRunOutput
    html_url: str
    started_at: str | None
    completed_at: str | None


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


class Reply(TypedDict):
    id: int
    url: str
    author: str
    body_text: str
    created_at: str


class ToRead(TypedDict):
    id: int
    url: str
    author: str
    created_at: str


class Thread(TypedDict):
    """A thread or comment as pr-comments' read.py lists it, with the fields the verdict reads."""

    id: int
    type: str
    url: str
    author: str
    author_is_bot: bool
    body_text: str
    created_at: str
    updated_at: str
    open: bool
    replies: list[Reply]
    reviewer_answering: ReplyReaction | None
    to_read: ToRead | None


class LastComment(TypedDict):
    author: str
    body_text: str
    created_at: str


class OpenThread(TypedDict):
    """An open thread as the verdict lists it: enough to tell what it is, with the whole thread left to read.py."""

    id: int
    type: str
    url: str
    author: str
    author_is_bot: bool
    body_text: str
    last_comment: LastComment


class ReviewerCheckRun(TypedDict):
    status: str
    conclusion: str | None
    title: str | None
    summary: str | None
    url: str
    started_at: str | None
    completed_at: str | None


class ReviewerResult(TypedDict):
    slug: str
    check_run: ReviewerCheckRun | None


class WaitingOnCheckRun(TypedDict):
    kind: Literal["check_run"]
    reviewer: str


class WaitingOnReviewerAnswering(TypedDict):
    kind: Literal["reviewer_answering"]
    reviewer: str
    thread_id: int
    reply_url: str


type WaitingOn = WaitingOnCheckRun | WaitingOnReviewerAnswering


class ReplyToRead(TypedDict):
    thread_id: int
    url: str
    reply_id: int
    author: str
    body_text: str
    created_at: str


class NewerText(TypedDict):
    """A comment or review body of the reviewer's that changed after the head commit, for the agent to read.

    It decides nothing. An edit counts as well as a new comment: CodeRabbit keeps one summary comment per PR and edits
    it in place.
    """

    id: int
    type: str
    url: str
    author: str
    body_text: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, kw_only=True)
class PullRequest:
    repo: str
    number: int
    description: str
    head_sha: str
    head_committed_at: str


@dataclass(frozen=True, kw_only=True)
class VerdictResult:
    verdict: Verdict
    opted_out: bool
    waiting_on: list[WaitingOn]
    reviewers: list[ReviewerResult]
    open_threads: list[OpenThread]
    to_read: list[ReplyToRead]
    newer_texts: list[NewerText]


def _opted_out(pr_description: str) -> bool:
    if REVIEWER_OPT_OUT in pr_description:
        return True
    return False


def _reviewer_run(check_runs: list[CheckRun]) -> CheckRun | None:
    for run in check_runs:
        if run["app"]["slug"] == REVIEWER_APP_SLUG:
            return run
    return None


def _reviewer_result(reviewer_run: CheckRun | None) -> ReviewerResult:
    if reviewer_run is None:
        return {"slug": REVIEWER_APP_SLUG, "check_run": None}
    return {
        "slug": REVIEWER_APP_SLUG,
        "check_run": {
            "status": reviewer_run["status"],
            "conclusion": reviewer_run["conclusion"],
            "title": reviewer_run["output"]["title"],
            "summary": reviewer_run["output"]["summary"],
            "url": reviewer_run["html_url"],
            "started_at": reviewer_run["started_at"],
            "completed_at": reviewer_run["completed_at"],
        },
    }


def _waiting_on(*, reviewer_run: CheckRun | None, threads: list[Thread]) -> list[WaitingOn]:
    waiting_on: list[WaitingOn] = []
    if reviewer_run is not None:
        if reviewer_run["status"] != "completed":
            waiting_on.append({"kind": "check_run", "reviewer": REVIEWER_APP_SLUG})
    for thread in threads:
        if thread["reviewer_answering"] is None:
            continue
        waiting_on.append(
            {
                "kind": "reviewer_answering",
                "reviewer": REVIEWER_APP_SLUG,
                "thread_id": thread["id"],
                # read.py sets reviewer_answering only for the user's reply that ends the thread
                "reply_url": thread["replies"][-1]["url"],
            }
        )
    return waiting_on


def _last_comment(thread: Thread) -> LastComment:
    last: Reply | Thread = thread
    if len(thread["replies"]) > 0:
        last = thread["replies"][-1]
    return {"author": last["author"], "body_text": last["body_text"], "created_at": last["created_at"]}


def _open_threads(threads: list[Thread]) -> list[OpenThread]:
    open_threads: list[OpenThread] = []
    for thread in threads:
        if not thread["open"]:
            continue
        open_threads.append(
            {
                "id": thread["id"],
                "type": thread["type"],
                "url": thread["url"],
                "author": thread["author"],
                "author_is_bot": thread["author_is_bot"],
                "body_text": thread["body_text"],
                "last_comment": _last_comment(thread),
            }
        )
    return open_threads


def _to_read(threads: list[Thread]) -> list[ReplyToRead]:
    replies_to_read: list[ReplyToRead] = []
    for thread in threads:
        to_read = thread["to_read"]
        if to_read is None:
            continue
        replies_to_read.append(
            {
                "thread_id": thread["id"],
                "url": to_read["url"],
                "reply_id": to_read["id"],
                "author": to_read["author"],
                # read.py lists to_read only when it is the thread's newest comment
                "body_text": thread["replies"][-1]["body_text"],
                "created_at": to_read["created_at"],
            }
        )
    return replies_to_read


def _newer_texts(*, threads: list[Thread], head_committed_at: str) -> list[NewerText]:
    newer_texts: list[NewerText] = []
    for thread in threads:
        if thread["author"] != _REVIEWER_LOGIN:
            continue
        if thread["type"] == "pulls/comments":
            continue
        if datetime.fromisoformat(thread["updated_at"]) <= datetime.fromisoformat(head_committed_at):
            continue
        newer_texts.append(
            {
                "id": thread["id"],
                "type": thread["type"],
                "url": thread["url"],
                "author": thread["author"],
                "body_text": thread["body_text"],
                "created_at": thread["created_at"],
                "updated_at": thread["updated_at"],
            }
        )
    return newer_texts


def _left_a_review_on_the_head(*, reviews: list[Review], head_sha: str) -> bool:
    for review in reviews:
        if review["user"]["login"] != _REVIEWER_LOGIN:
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
    *, pull_request: PullRequest, check_runs: list[CheckRun], reviews: list[Review], threads: list[Thread]
) -> VerdictResult:
    opted_out = _opted_out(pull_request.description)
    reviewer_run = _reviewer_run(check_runs)
    open_threads = _open_threads(threads)
    waiting_on = _waiting_on(reviewer_run=reviewer_run, threads=threads)
    if len(waiting_on) > 0:
        verdict = Verdict.RUNNING
    elif len(open_threads) > 0:
        verdict = Verdict.FLAGGED
    elif reviewer_run is None:
        if opted_out:
            verdict = Verdict.IGNORED
        else:
            verdict = Verdict.NO_REVIEW_OF_HEAD
    elif _reviewed(reviewer_run=reviewer_run, reviews=reviews, head_sha=pull_request.head_sha):
        verdict = Verdict.REVIEWED
    else:
        verdict = Verdict.CHECK_COMPLETED
    return VerdictResult(
        verdict=verdict,
        opted_out=opted_out,
        waiting_on=waiting_on,
        reviewers=[_reviewer_result(reviewer_run)],
        open_threads=open_threads,
        to_read=_to_read(threads),
        newer_texts=_newer_texts(threads=threads, head_committed_at=pull_request.head_committed_at),
    )


def report_json(*, pull_request: PullRequest, timed_out: bool, result: VerdictResult) -> str:
    return json.dumps(
        {
            "verdict": result.verdict,
            "repo": pull_request.repo,
            "pr": pull_request.number,
            "head": pull_request.head_sha,
            "head_committed_at": pull_request.head_committed_at,
            "opted_out": result.opted_out,
            "timed_out": timed_out,
            "waiting_on": result.waiting_on,
            "reviewers": result.reviewers,
            "open_threads": result.open_threads,
            "to_read": result.to_read,
            "newer_texts": result.newer_texts,
        }
    )
