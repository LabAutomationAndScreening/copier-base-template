# /// script
# requires-python = ">=3.12"
# ///
"""Wait for the AI reviewer on a PR's head commit, then print one line of JSON saying what came of it.

Meant to run as a background command, so the caller gets one notification when there is something to act on instead of
polling for it. The reviewer is CodeRabbit for now, recognized by its GitHub App.

The verdict comes only from structured signals: the reviewer's check run on the head, its reviews, and which threads
pr-comments' read.py counts as open. The reviewer's wording is never interpreted, since it changes without notice, and
a misread one would pass a head nobody reviewed. Its texts are handed over as they are, for the agent to judge.

`verdict`, first match wins:

- running (exit 1): the deadline passed with the check run on the head unfinished, or with the reviewer's reaction
  still announcing an answer to the current user's last reply in a thread. `waiting_on` says which. Until the deadline
  either one just keeps the script waiting.
- flagged (exit 1): something on the PR awaits an answer from the current user, whoever wrote it and whichever commit
  it is about; `open_threads` lists it. While no check run is on the head yet, this waits out the grace window like the
  last two below, so that an older thread doesn't end the wait before the review it is for has started.
- reviewed (exit 0): the check run on the head succeeded, nothing is open, and the reviewer left no review on the head,
  which is how it reports having found nothing.
- check_completed (exit 1): the check run on the head finished and nothing is open, yet that doesn't show a review
  without findings: it ended some other way (rate limited, paused, cancelled), or there is a review of the head whose
  text was marked read. Not a pass: read the check run's title and summary in `reviewers`, and `newer_texts`.
- ignored (exit 0): no check run appeared on the head within the grace window, and the PR's description opts out.
- no_review_of_head (exit 1): no check run appeared on the head within the grace window. A repo without an AI reviewer
  ends here too.

Exit 2 means there is no verdict: nothing on stdout, and the error (gh failing, bad arguments) on stderr. A few polls
in a row may fail before it comes to that, unless GitHub says the PR or repo isn't there or both time limits have passed.

Every key is always present. `newer_texts` is what the reviewer wrote or edited after the head commit, outside inline
threads; `to_read` is replies in resolved threads that the current user hasn't answered. Neither affects the verdict.

A push while it waits moves it on to the new head, with a grace window of its own; the deadline still counts from the
start.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal
from typing import TypedDict

REVIEWER_APP_SLUG = "coderabbitai"
# GitHub names an app's bot account after the app
_REVIEWER_LOGIN = f"{REVIEWER_APP_SLUG}[bot]"
# the same rule as `ignored` in the backport-copier-change skill's ai_reviewers/coderabbit.py, so that skill never pauses
# a reviewer this says was told to skip the PR
_REVIEWER_OPT_OUT = re.compile(r"@coderabbitai\s+ignore\b", re.IGNORECASE)

_READ_PR_COMMENTS = Path(__file__).parents[3] / ".claude" / "skills" / "pr-comments" / "read.py"
_GH_TIMEOUT_SECONDS = 30
# read.py limits each of its own gh calls, but makes one more per thread a bot may have reacted in, one after another
_READ_THREADS_TIMEOUT_SECONDS = 300
# a blip in GitHub or the network shouldn't end a long wait
MAX_CONSECUTIVE_FAILED_POLLS = 5
# what gh prints when the PR or repo doesn't exist, or the credentials can't see it, which no retry fixes
_NOT_FOUND_MARKER = "HTTP 404"
# gh's exit status when it has no credentials at all (`gh help exit-codes`)
_GH_EXIT_AUTH_REQUIRED = 4
_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN")
# argparse's own status for bad arguments, so every exit without a verdict has the same one
_EXIT_NO_VERDICT = 2


class Verdict(StrEnum):
    REVIEWED = "reviewed"
    CHECK_COMPLETED = "check_completed"
    FLAGGED = "flagged"
    RUNNING = "running"
    NO_REVIEW_OF_HEAD = "no_review_of_head"
    IGNORED = "ignored"


_NOTHING_TO_ACT_ON = frozenset({Verdict.REVIEWED, Verdict.IGNORED})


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
    settled_by_reaction: ReplyReaction | None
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
    if _REVIEWER_OPT_OUT.search(pr_description) is not None:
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
        # it left both reactions: it announced an answer, then settled the reply without writing one
        if thread["settled_by_reaction"] is not None:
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


class CallFailedError(Exception):
    """A gh call, or the run of pr-comments' read.py, exited with an error or took too long."""


def run_within(args: list[str], *, timeout_seconds: float, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 # gh and our own script are the only executables, and every value is its own argument
            args, check=False, capture_output=True, text=True, timeout=timeout_seconds, env=env
        )
    except subprocess.TimeoutExpired as e:
        raise CallFailedError(str(e)) from e


def _output(completed: subprocess.CompletedProcess[str]) -> str:
    if completed.returncode != 0:
        raise CallFailedError(f"{completed.args} exited with {completed.returncode}:\n{completed.stderr}")
    return completed.stdout


class _Commit(TypedDict):
    sha: str


class _Repository(TypedDict):
    full_name: str


class _Base(TypedDict):
    repo: _Repository


class _PullRequestResponse(TypedDict):
    body: str | None
    head: _Commit
    base: _Base


class _Signature(TypedDict):
    date: str


class _CommitDetails(TypedDict):
    committer: _Signature


class _CommitResponse(TypedDict):
    commit: _CommitDetails


class _CheckRunsPage(TypedDict):
    check_runs: list[CheckRun]


# What json.loads returns is declared, not checked, to have GitHub's documented shape: checking it would take a library,
# and the task runs this with a bare python3, so there is none.


def _gh_api(path: str, *options: str) -> str:
    """Return gh's answer, asked for with the stored login, or with the environment's token when none is stored.

    gh itself prefers the token, but the GITHUB_TOKEN a codespace injects reaches only the codespace's own repository.
    pr-comments' read.py chooses the same way.
    """
    args = ["gh", "api", path, *options]
    env_without_tokens = {name: value for name, value in os.environ.items() if name not in _TOKEN_NAMES}
    completed = run_within(args, timeout_seconds=_GH_TIMEOUT_SECONDS, env=env_without_tokens)
    if completed.returncode == _GH_EXIT_AUTH_REQUIRED:
        completed = run_within(args, timeout_seconds=_GH_TIMEOUT_SECONDS, env=dict(os.environ))
    return _output(completed)


def _head_moved(pull_request: PullRequest) -> bool:
    now: _PullRequestResponse = json.loads(_gh_api(f"repos/{pull_request.repo}/pulls/{pull_request.number}"))
    if now["head"]["sha"] != pull_request.head_sha:
        return True
    return False


def _read_pull_request(*, repo: str | None, pr_number: int) -> PullRequest:
    repo_path = repo
    if repo_path is None:
        # gh fills these in from the current directory's checkout
        repo_path = "{owner}/{repo}"
    pull_request: _PullRequestResponse = json.loads(_gh_api(f"repos/{repo_path}/pulls/{pr_number}"))
    full_name = pull_request["base"]["repo"]["full_name"]
    description = pull_request["body"]
    if description is None:
        description = ""
    head_sha = pull_request["head"]["sha"]
    head_commit: _CommitResponse = json.loads(_gh_api(f"repos/{full_name}/commits/{head_sha}"))
    return PullRequest(
        repo=full_name,
        number=pr_number,
        description=description,
        head_sha=head_sha,
        head_committed_at=head_commit["commit"]["committer"]["date"],
    )


def _read_threads(*, repo: str, pr_number: int) -> list[Thread]:
    completed = run_within(
        [sys.executable, str(_READ_PR_COMMENTS), str(pr_number), "--repo", repo, "--all", "--include-bot-comments"],
        timeout_seconds=_READ_THREADS_TIMEOUT_SECONDS,
        env=dict(os.environ),
    )
    threads: list[Thread] = json.loads(_output(completed))
    return threads


def _current_verdict(pull_request: PullRequest) -> VerdictResult:
    # read first: the reviewer posts its review a few seconds before its check run completes, so once the run shows as
    # completed, every later read sees that review; read the other way round, the review could be missed
    check_run_pages: list[_CheckRunsPage] = json.loads(
        _gh_api(f"repos/{pull_request.repo}/commits/{pull_request.head_sha}/check-runs", "--paginate", "--slurp")
    )
    review_pages: list[list[Review]] = json.loads(
        _gh_api(f"repos/{pull_request.repo}/pulls/{pull_request.number}/reviews", "--paginate", "--slurp")
    )
    return compute_verdict(
        pull_request=pull_request,
        check_runs=[run for page in check_run_pages for run in page["check_runs"]],
        reviews=[review for page in review_pages for review in page],
        threads=_read_threads(repo=pull_request.repo, pr_number=pull_request.number),
    )


@dataclass(frozen=True, kw_only=True)
class _Limits:
    grace_seconds: float
    deadline_seconds: float
    poll_seconds: float


@dataclass(frozen=True, kw_only=True)
class _Outcome:
    pull_request: PullRequest
    result: VerdictResult
    timed_out: bool


def _no_check_run_on_the_head(result: VerdictResult) -> bool:
    for reviewer in result.reviewers:
        if reviewer["check_run"] is not None:
            return False
    return True


def _worth_another_try(*, error: CallFailedError, failed_polls: int, give_up_at: float) -> bool:
    if _NOT_FOUND_MARKER in str(error):
        return False
    if failed_polls >= MAX_CONSECUTIVE_FAILED_POLLS:
        return False
    if time.monotonic() >= give_up_at:
        # each try can take minutes when calls hang, so trying on would carry the wait far past its limits
        return False
    return True


def _wait(*, repo: str | None, pr_number: int, limits: _Limits) -> _Outcome:
    started = time.monotonic()
    head_sha: str | None = None
    head_first_seen = started
    give_up_on_failures_at = started + max(limits.grace_seconds, limits.deadline_seconds)
    failed_polls = 0
    while True:
        try:
            pull_request = _read_pull_request(repo=repo, pr_number=pr_number)
            result = _current_verdict(pull_request)
            if _head_moved(pull_request):
                # what this poll read is about a commit a push has replaced, so it says nothing about the new one
                continue
        except CallFailedError as e:
            failed_polls += 1
            if not _worth_another_try(error=e, failed_polls=failed_polls, give_up_at=give_up_on_failures_at):
                raise
            # the last look starts when the limits end at the latest
            time.sleep(min(limits.poll_seconds, max(0.0, give_up_on_failures_at - time.monotonic())))
            continue
        failed_polls = 0
        now = time.monotonic()
        if pull_request.head_sha != head_sha:
            head_sha = pull_request.head_sha
            head_first_seen = now
        if result.verdict == Verdict.RUNNING:
            wait_until = started + limits.deadline_seconds
        elif _no_check_run_on_the_head(result):
            wait_until = head_first_seen + limits.grace_seconds
        else:
            return _Outcome(pull_request=pull_request, result=result, timed_out=False)
        remaining_seconds = wait_until - now
        if remaining_seconds <= 0:
            timed_out = result.verdict == Verdict.RUNNING
            return _Outcome(pull_request=pull_request, result=result, timed_out=timed_out)
        time.sleep(min(limits.poll_seconds, remaining_seconds))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _ = parser.add_argument("pr", type=int, help="PR number")
    _ = parser.add_argument("--repo", help="OWNER/NAME of a repo other than the current checkout's")
    _ = parser.add_argument("--poll-seconds", type=float, default=30, help="how long to wait between looks at the PR")
    _ = parser.add_argument(
        "--grace-minutes",
        type=float,
        default=10,
        help="how long the reviewer's check run may take to appear on the head",
    )
    _ = parser.add_argument(
        "--deadline-minutes", type=float, default=25, help="how long to wait for a reviewer that is still at work"
    )
    args = parser.parse_args()
    try:
        outcome = _wait(
            repo=args.repo,
            pr_number=args.pr,
            limits=_Limits(
                grace_seconds=args.grace_minutes * 60,
                deadline_seconds=args.deadline_minutes * 60,
                poll_seconds=args.poll_seconds,
            ),
        )
    except CallFailedError as e:
        _ = sys.stderr.write(f"{e}\n")
        sys.exit(_EXIT_NO_VERDICT)
    print(  # noqa: T201 # the verdict is the script's output
        report_json(pull_request=outcome.pull_request, timed_out=outcome.timed_out, result=outcome.result)
    )
    if outcome.result.verdict not in _NOTHING_TO_ACT_ON:
        sys.exit(1)


if __name__ == "__main__":
    main()
