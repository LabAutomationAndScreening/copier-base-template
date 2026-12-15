import json
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import TypedDict

from faker import Faker
from pydantic import TypeAdapter
from wait_for_ai_review import CheckRun

from ..fake_gh import FakeGh

_CHECK_RUNS_DIR = Path(__file__).parent / "__recorded_responses__" / "check_runs"
CODERABBIT_LOGIN = "coderabbitai[bot]"


def recorded_check_runs(conclusion: str) -> list[CheckRun]:
    """Return the CodeRabbit check runs GitHub returned for a commit whose run ended with `conclusion`.

    Each file is GitHub's check-runs response for one commit of a copier-base-template PR, filtered to CodeRabbit's
    check, whose run on that commit ended with the conclusion the file is named for. Which PR and commit is arbitrary;
    the scope token in the links to CodeRabbit's site is redacted.
    """
    recorded = json.loads((_CHECK_RUNS_DIR / f"{conclusion}.json").read_text())
    return TypeAdapter(list[CheckRun]).validate_python(recorded["check_runs"])


def in_progress(check_run: CheckRun) -> CheckRun:
    """Return a recorded check run as GitHub reports it while the run is still going: in progress, no conclusion yet."""
    return {**check_run, "status": "in_progress", "conclusion": None}


def github_time(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class _Comment(TypedDict):
    id: int
    html_url: str
    user: dict[str, str]
    body: str
    created_at: str
    updated_at: str


class PullRequestOnGitHub:
    """A pull request the fake gh describes in answer to every call the script makes, pr-comments' read.py included.

    It starts with nothing on it: no check run on its head, no review, no comment. Each method puts something there.
    """

    def __init__(self, *, fake_gh: FakeGh, faker: Faker):
        self._fake_gh = fake_gh
        self._faker = faker
        self.repo = f"{faker.user_name()}/{faker.slug()}"
        self.number = faker.random_int(min=1)
        self.head_sha = faker.sha1()
        self.head_commit_moment = faker.date_time(tzinfo=UTC)
        self.current_user = faker.user_name()
        self.description: str | None = faker.paragraph()
        self._reviews: list[dict[str, object]] = []
        self._review_nodes: list[dict[str, object]] = []
        self._inline_comments: list[Mapping[str, object]] = []
        self._top_level_comments: list[dict[str, object]] = []
        fake_gh.respond(args=["api", "user"], stdout=json.dumps({"login": self.current_user}))
        self.respond_head(repo_path=self.repo)
        self.respond_check_runs([])
        self._respond_comments()

    @property
    def pull_request_args(self) -> list[str]:
        return ["api", f"repos/{self.repo}/pulls/{self.number}"]

    @property
    def check_runs_args(self) -> list[str]:
        return ["api", f"repos/{self.repo}/commits/{self.head_sha}/check-runs", "--paginate", "--slurp"]

    @property
    def reviews_args(self) -> list[str]:
        return ["api", f"repos/{self.repo}/pulls/{self.number}/reviews", "--paginate", "--slurp"]

    @property
    def inline_comments_args(self) -> list[str]:
        return ["api", f"repos/{self.repo}/pulls/{self.number}/comments", "--paginate", "--slurp"]

    @property
    def top_level_comments_args(self) -> list[str]:
        return ["api", f"repos/{self.repo}/issues/{self.number}/comments", "--paginate", "--slurp"]

    def respond_head(self, *, repo_path: str) -> None:
        """Answer with the pull request as it stands now, for a caller that names its repo as `repo_path`."""
        self._fake_gh.respond(
            args=["api", f"repos/{repo_path}/pulls/{self.number}"], stdout=json.dumps(self.as_listed_by_github())
        )
        self._respond_head_commit()

    def push_after_first_poll(self, check_runs: list[CheckRun], *later_polls: list[CheckRun]) -> None:
        """Have the second and later polls find a new commit at the head, with `check_runs` and then `later_polls` on it."""
        # a poll looks at the head twice: before it reads anything and after
        self._push(looks_before_the_push=2)
        self.respond_check_runs(check_runs, *later_polls)

    def push_during_first_poll(self, check_runs: list[CheckRun]) -> None:
        """Move the head to a new commit with `check_runs` on it while the first poll is reading the old head."""
        self._push(looks_before_the_push=1)
        self.respond_check_runs(check_runs)

    def _push(self, *, looks_before_the_push: int) -> None:
        before = json.dumps(self.as_listed_by_github())
        self.head_sha = self._faker.sha1()
        self._fake_gh.respond_in_turn(
            args=self.pull_request_args,
            stdouts=[*[before] * looks_before_the_push, json.dumps(self.as_listed_by_github())],
        )
        self._respond_head_commit()

    def _respond_head_commit(self) -> None:
        self._fake_gh.respond(
            args=["api", f"repos/{self.repo}/commits/{self.head_sha}"],
            stdout=json.dumps({"commit": {"committer": {"date": github_time(self.head_commit_moment)}}}),
        )

    def as_listed_by_github(self) -> dict[str, object]:
        return {
            "number": self.number,
            "body": self.description,
            "head": {"sha": self.head_sha},
            "base": {"repo": {"full_name": self.repo}},
        }

    def respond_check_runs(self, *polls: list[CheckRun]) -> None:
        """Answer each poll's question for the head's check runs with the next of `polls`, then with the last one."""
        self._fake_gh.respond_in_turn(
            args=self.check_runs_args,
            stdouts=[json.dumps([{"total_count": len(runs), "check_runs": runs}]) for runs in polls],
        )

    def add_review_of_head(self, *, body: str, marked_read: bool = False) -> int:
        """Have CodeRabbit review the head with `body`, a review the current user gave a thumbs up if `marked_read`."""
        review = self._comment(author=CODERABBIT_LOGIN, body=body)
        self._reviews.append(
            {**review, "submitted_at": github_time(self.head_commit_moment), "commit_id": self.head_sha}
        )
        self._review_nodes.append(
            {
                "url": review["html_url"],
                "updatedAt": github_time(self.head_commit_moment),
                "reactionGroups": [{"content": "THUMBS_UP", "viewerHasReacted": marked_read}],
            }
        )
        self._respond_comments()
        return review["id"]

    def add_inline_thread_of_coderabbits(self) -> int:
        """Start an unresolved thread on a line of the diff, with CodeRabbit's comment as its only one."""
        comment = self._comment(author=CODERABBIT_LOGIN, body=self._faker.paragraph())
        self._inline_comments.append(comment)
        self._respond_comments()
        return comment["id"]

    def add_reply_of_the_current_user(self, *, thread_id: int, coderabbits_reaction: str | None) -> str:
        """End the thread with the current user's reply, carrying a reaction of CodeRabbit's unless that is None."""
        reply = self._comment(author=self.current_user, body=self._faker.paragraph())
        self._inline_comments.append({**reply, "in_reply_to_id": thread_id})
        reactions: list[dict[str, object]] = []
        if coderabbits_reaction is not None:
            reactions.append(
                {
                    "user": {"login": CODERABBIT_LOGIN},
                    "content": coderabbits_reaction,
                    "created_at": github_time(self.head_commit_moment),
                }
            )
        self._fake_gh.respond(
            args=["api", f"repos/{self.repo}/pulls/comments/{reply['id']}/reactions", "--paginate", "--slurp"],
            stdout=json.dumps([reactions]),
        )
        self._respond_comments()
        return reply["html_url"]

    def add_summary_comment_of_coderabbits(self, *, body: str, created_at: datetime, updated_at: datetime) -> None:
        comment = self._comment(author=CODERABBIT_LOGIN, body=body)
        self._top_level_comments.append(
            {**comment, "created_at": github_time(created_at), "updated_at": github_time(updated_at)}
        )
        self._respond_comments()

    def _comment(self, *, author: str, body: str) -> _Comment:
        comment_id = self._faker.unique.random_int()
        return {
            "id": comment_id,
            "html_url": f"https://github.com/{self.repo}/pull/{self.number}#{comment_id}",
            "user": {"login": author},
            "body": body,
            "created_at": github_time(self.head_commit_moment),
            "updated_at": github_time(self.head_commit_moment),
        }

    def _respond_comments(self) -> None:
        self._fake_gh.respond(args=self.reviews_args, stdout=json.dumps([self._reviews]))
        self._fake_gh.respond(args=self.inline_comments_args, stdout=json.dumps([self._inline_comments]))
        self._fake_gh.respond(args=self.top_level_comments_args, stdout=json.dumps([self._top_level_comments]))
        self._respond_connection("reviewThreads", nodes=[])
        self._respond_connection("reviews", nodes=self._review_nodes)

    def _respond_connection(self, connection: str, *, nodes: list[dict[str, object]]) -> None:
        page = {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}
        self._fake_gh.respond_graphql(
            connection=connection, stdout=json.dumps({"data": {"repository": {"pullRequest": {connection: page}}}})
        )
