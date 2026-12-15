#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# ///
"""Read a PR's comments, grouped into threads, for the pr-comments skill.

Usage:
  read.py <pr_number> [--repo OWNER/NAME]                        actionable threads (the default)
  read.py <pr_number> --needs-verification [--repo OWNER/NAME]   AI review findings with a reply awaiting a verdict
  read.py <pr_number> --thread <comment id> [--repo OWNER/NAME]  one thread or top-level comment, whatever its state
  read.py <pr_number> --settled-by-reaction [--repo OWNER/NAME]  unresolved threads a bot settled with a reaction
  read.py <pr_number> --to-read [--repo OWNER/NAME]              resolved threads where someone answered your reply
  read.py <pr_number> --all [--repo OWNER/NAME]                resolved and addressed threads and comments too
  read.py <pr_number> --all --include-bot-comments               AI reviewers' top-level comments too (or with --thread)

Without --repo, the PR belongs to the current directory's origin remote. In place of --repo, --checkout PATH reads as
if run from that checkout of another repo: the PR belongs to its origin remote, and `current_line` is worked out at its
HEAD. gh prefers the login `gh auth login` stored, which reaches every repo the user can, over a codespace's
repo-scoped GITHUB_TOKEN; with no stored login it uses the environment's GH_TOKEN or GITHUB_TOKEN.

Outputs JSON array of comment threads to stdout. Each entry:
  {
    "id": <root comment id>,
    "type": "pulls/comments" | "issues/comments" | "pulls/reviews",
    "url": "<html url of the root comment>",
    "author": "<login>",
    "author_is_bot": <bool>,
    "body": "<text>",
    "body_text": "<body with the reviewer's AI-agent prompt block, HTML comments and HTML tags removed; code untouched>",
    "created_at": "<iso8601>",
    "updated_at": "<iso8601; when it was last changed, created_at's moment or later>",
    "path": "<file path, pulls/comments only>",
    "line": <line number, pulls/comments with subject_type "line" only>,
    "subject_type": "line" | "file" | null,
    "outdated": <true when the commented line changed after the comment was made>,
    "original_line": <line number in original_commit_id, pulls/comments only>,
    "original_commit_id": "<sha the comment was made on, or the review's commit; null for issues/comments>",
    "current_line": <where original_line is at the current directory's HEAD; null if that line changed, or for a
                     file-level comment, or when original_commit_id is not in the current directory's repo>,
    "line_changed": <true if original_line has been changed or deleted since original_commit_id; null if unknown>,
    "resolved": <bool; always false for issues/comments and pulls/reviews, which GitHub cannot resolve>,
    "open": <bool; whether it is actionable, i.e. in the default output>,
    "ai_review": null | {
      "finding_id": "<e.g. F8>",
      "related": [{"finding_id", "comment_id", "open"}, ...],
      "status": "open" | "awaiting_verification" | "accepted" | "disputed",
      "verdict_rounds": <number of verdicts posted so far>
    },
    "replies": [{"id", "url", "author", "author_is_bot", "body", "body_text", "created_at", "updated_at",
                 "ai_review_verdict"}, ...],
    "settled_by_reaction": null | {"reply_id", "reactor", "content", "created_at"},
    "reviewer_answering": null | {"reply_id", "reactor", "content", "created_at"},
    "to_read": null | {"id", "url", "author", "created_at"}
  }

When a comment is outdated, `line` falls back to `original_line`, which is a line number in original_commit_id, not in
the current code.

`ai_review` is set on findings from an AI code review. They carry the current user as author (they are posted under
the account of whoever ran the review), so they are kept despite the filters below until the user replies. In
`related`, comment_id is null when the related finding is not on this PR, and open says whether it is still in the
default output. `status` says who the thread is waiting on:
  - open: no reply from the current user yet, or someone else has the last word
  - awaiting_verification: the current user replied and no verdict has judged that reply yet
  - accepted / disputed: the last reply is a verdict by an independent verifier on the user's reply. A disputed
    thread is actionable again.

A reply's `ai_review_verdict` is null, or {"verdict": "accept" | "disagree", "round": <n>} for a verdict. For a
top-level comment or a review body, `replies` are the current user's comments that carry the reply marker for it (see
utils.py).

A pulls/reviews entry is a review's own body, which can hold findings outside any inline thread: CodeRabbit lists its
follow-ups, nitpicks and outside-diff comments there. Every non-empty one is listed, a bot's like a person's, and its
content is not judged here: a bot's can be a mere summary of its inline threads, but a pattern telling the two apart
hides findings as soon as the bot changes its layout. Its `id` is the review's.

Filtered out of the default output:
  - Resolved threads
  - AI reviewers' (CodeRabbit, Copilot) top-level comments: summaries, walkthroughs, chat replies
  - Threads whose most recent comment is by the current user (already addressed), unless that comment is an AI
    review finding or a verdict disputing the reply to one
  - Top-level PR comments authored by the current user, unless they are an AI review finding
  - Top-level PR comments the current user has replied to (via post.py, which marks the reply), unless the last
    reply is a verdict disputing it
  - Review bodies the current user has replied to (via post.py, likewise), or marked as read by reacting to the review
    with a thumbs up; anyone else's thumbs up doesn't count

`settled_by_reaction` is set on an unresolved inline thread opened by a bot reviewer when the current user's reply is
its last comment and the reviewer has reacted to that reply with a reaction that means no answer is coming (CodeRabbit's
rocket; its eyes means an answer is still on the way). Such a thread is addressed, so it is not in the default output,
yet the reviewer won't resolve it either: CodeRabbit resolves only what it sees fixed. `--settled-by-reaction` lists
these threads so a caller can offer to resolve them.

`reviewer_answering` is set on the same kind of thread when the reviewer has instead reacted to that reply with a
reaction that means an answer is on the way (CodeRabbit's eyes). The answer can disagree, so a caller waiting on the
review waits for it. The thread is not `open` meanwhile: the current user's reply is its last comment. Both fields come
from the one reactions request per candidate reply, and both are set when the reviewer left both reactions.

`to_read` is set on a resolved inline thread whose newest comment is someone else's reply after one of the current
user's, and names that comment. A reviewer can resolve a thread and raise a new point in the same reply (CodeRabbit
does), and the default output leaves resolved threads out, so nothing else would show it. CodeRabbit's plain
acceptances arrive the same way, so the flag means read it, not answer it: the thread is not `open`. Once the current
user replies, their reply is the newest comment and the flag clears. `--to-read` lists these threads.

`--all` brings back resolved and addressed threads and top-level comments, each with the `resolved` and `open` flags
that say where it stands, so the caller can tell three resolved threads from none at all. AI reviewers' top-level
comments and the current user's own top-level comments stay out: a reply the user posted appears under the comment it
answers. `--include-bot-comments` lists AI reviewers' top-level comments as well, with `--all` or `--thread`, so a
caller can confirm that a reviewer acted on a command (CodeRabbit's "Reviews paused.", say). They are never `open`:
there is nothing to answer.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).parent))
from utils import VERDICT_DISAGREE
from utils import ReviewState
from utils import gh_rest
from utils import map_line_between
from utils import parse_ai_review_finding
from utils import parse_ai_review_verdict
from utils import parse_issue_comment_reply
from utils import parse_pr_arguments
from utils import parse_review_reply
from utils import print_or_exit_on_gh_error
from utils import review_states_by_url
from utils import review_threads
from utils import strip_markup


def fetch_current_user_login() -> str:
    return gh_rest("api", "user")["login"]


_BOT_LOGINS = frozenset({"coderabbitai[bot]", "copilot-pull-request-reviewer[bot]", "Copilot"})


class _ReplyReactions(NamedTuple):
    """The reactions with which a bot reviewer answers the current user's reply that is the last comment in its thread.

    `settling`: no answer is coming. CodeRabbit puts a rocket on a reply it doesn't dispute, such as an accepted
    deferral, and leaves the thread open, since it resolves only what it sees fixed.
    `answering`: an answer is on the way, and it can disagree. CodeRabbit puts eyes on a reply it is still answering.
    """

    settling: frozenset[str]
    answering: frozenset[str]


_REPLY_REACTIONS_BY_BOT = {
    "coderabbitai[bot]": _ReplyReactions(settling=frozenset({"rocket"}), answering=frozenset({"eyes"}))
}


def _login_from_comment(c: dict[str, Any]) -> str:
    user = c.get("user")
    if user is None:
        return "ghost"
    login = user.get("login")
    if not isinstance(login, str):
        return "ghost"
    return login


def _author_is_bot(c: dict[str, Any]) -> bool:
    user = c.get("user")
    if user is None:
        return False
    if user.get("type") == "Bot":
        return True
    return user.get("login", "") in _BOT_LOGINS


def is_bot_pr_body_comment(c: dict[str, Any]) -> bool:
    if "user" not in c or c["user"] is None:
        return False
    return c["user"].get("login", "") in _BOT_LOGINS


def fetch_resolved_html_urls(*, owner: str, repo: str, pr_number: int) -> set[str]:
    """Return the HTML URL of the root comment from each resolved review thread.

    We match resolved threads to REST comments via html_url rather than by ID
    because GraphQL databaseId does not equal the REST pulls/comments id field,
    so ID-based matching produces 404s on the replies endpoint.
    """
    resolved: set[str] = set()
    for thread in review_threads(owner=owner, repo=repo, pr_number=pr_number):
        if thread.is_resolved:
            resolved.add(thread.root_url)
    return resolved


def _reply_entry(c: dict[str, Any]) -> dict[str, Any]:
    verdict = parse_ai_review_verdict(c["body"])
    return {
        "id": c["id"],
        "url": c.get("html_url", ""),
        "author": _login_from_comment(c),
        "author_is_bot": _author_is_bot(c),
        "body": c["body"],
        "body_text": strip_markup(c["body"]),
        "created_at": c["created_at"],
        "updated_at": c["updated_at"],
        "ai_review_verdict": None if verdict is None else {"verdict": verdict.verdict, "round": verdict.round},
    }


def _addressed_by_current_user(thread: dict[str, Any], current_user: str) -> bool:
    replies: list[dict[str, Any]] = thread["replies"]
    if replies:
        last = replies[-1]
        if last["author"] != current_user:
            return False
        # a verdict is posted under the current user's account too, and one disputing the reply reopens the thread
        verdict = last["ai_review_verdict"]
        if verdict is None:
            return True
        return verdict["verdict"] != VERDICT_DISAGREE
    # an AI review finding is posted under the current user's account but still awaits their response
    if thread["_ai_review"] is not None:
        return False
    return thread["author"] == current_user


def _ai_review_status(thread: dict[str, Any], current_user: str) -> str:
    replies: list[dict[str, Any]] = thread["replies"]
    if not replies:
        return "open"
    last = replies[-1]
    if last["author"] != current_user:
        return "open"
    verdict = last["ai_review_verdict"]
    if verdict is None:
        return "awaiting_verification"
    if verdict["verdict"] == VERDICT_DISAGREE:
        return "disputed"
    return "accepted"


def _reply_a_bot_could_react_to(*, thread: dict[str, Any], current_user: str) -> int | None:
    """Return the ID of the current user's reply that ends an unresolved inline thread a bot reviewer opened, if any.

    Only an inline thread can be resolved, so only one can be settled by a reaction.
    """
    if thread["type"] != "pulls/comments":
        return None
    if thread["resolved"]:
        return None
    if thread["author"] not in _REPLY_REACTIONS_BY_BOT:
        return None
    replies: list[dict[str, Any]] = thread["replies"]
    if not replies:
        return None
    if replies[-1]["author"] != current_user:
        return None
    return replies[-1]["id"]


class _ReactionsToReply(NamedTuple):
    settled_by_reaction: dict[str, Any] | None
    reviewer_answering: dict[str, Any] | None


def _reactions_to_reply(*, thread: dict[str, Any], owner: str, repo: str, current_user: str) -> _ReactionsToReply:
    """Return how a bot reviewer reacted to the current user's last reply in its thread: settled it, is answering it.

    A REST comment carries reaction counts but not who reacted, so the reactions endpoint is asked, once per
    candidate reply, and that one answer gives both.
    """
    reply_id = _reply_a_bot_could_react_to(thread=thread, current_user=current_user)
    if reply_id is None:
        return _ReactionsToReply(settled_by_reaction=None, reviewer_answering=None)
    reviewer = thread["author"]
    known = _REPLY_REACTIONS_BY_BOT[reviewer]
    reactions: list[dict[str, Any]] = gh_rest(
        "api", f"repos/{owner}/{repo}/pulls/comments/{reply_id}/reactions", "--paginate"
    )
    settled: dict[str, Any] | None = None
    answering: dict[str, Any] | None = None
    for reaction in reactions:
        if _login_from_comment(reaction) != reviewer:
            continue
        found = {
            "reply_id": reply_id,
            "reactor": reviewer,
            "content": reaction["content"],
            "created_at": reaction["created_at"],
        }
        if reaction["content"] in known.settling:
            if settled is None:
                settled = found
            continue
        if reaction["content"] in known.answering:
            if answering is None:
                answering = found
    return _ReactionsToReply(settled_by_reaction=settled, reviewer_answering=answering)


def _with_reply_reactions(
    entries: list[dict[str, Any]], *, owner: str, repo: str, current_user: str
) -> list[dict[str, Any]]:
    """Set `settled_by_reaction` and `reviewer_answering` on each of `entries`, asking GitHub about these entries only.

    Each candidate reply costs a request, so callers pass only the entries they will return, never the whole PR,
    except when looking for settled threads, where every entry is a candidate.
    """
    for e in entries:
        reactions = _reactions_to_reply(thread=e, owner=owner, repo=repo, current_user=current_user)
        e["settled_by_reaction"] = reactions.settled_by_reaction
        e["reviewer_answering"] = reactions.reviewer_answering
    return entries


def _reply_to_read(*, thread: dict[str, Any], current_user: str) -> dict[str, Any] | None:
    """Return the newest comment of a resolved inline thread when it is someone else's reply after the current user's.

    A thread the current user never replied in is left out: a reviewer that resolves its own finding with a note, such
    as one saying the finding was fixed, answers nobody.
    """
    if thread["type"] != "pulls/comments":
        return None
    if not thread["resolved"]:
        return None
    replies: list[dict[str, Any]] = thread["replies"]
    if not replies:
        return None
    newest = replies[-1]
    if newest["author"] == current_user:
        return None
    for reply in replies:
        if reply["author"] == current_user:
            return {key: newest[key] for key in ("id", "url", "author", "created_at")}
    return None


def _line_anchor(c: dict[str, Any]) -> tuple[str, int, str] | None:
    """Return the path, line and commit an inline comment was made on, or None for a file-level or incomplete one."""
    path = c.get("path")
    original_line = c.get("original_line")
    original_commit = c.get("original_commit_id")
    if c.get("subject_type") == "file":
        return None
    if path is None:
        return None
    if original_line is None:
        return None
    if original_commit is None:
        return None
    return path, original_line, original_commit


def _current_position(c: dict[str, Any]) -> tuple[int | None, bool | None]:
    """Return where an inline comment's original line is at HEAD, and whether that line has changed since.

    Both are None for a file-level comment, or when the commit the comment was made on isn't available locally.
    """
    anchor = _line_anchor(c)
    if anchor is None:
        return None, None
    path, original_line, original_commit = anchor
    try:
        current_line = map_line_between(path=path, line=original_line, from_commit=original_commit, to_commit="HEAD")
    except subprocess.CalledProcessError:
        return None, None
    if current_line is None:
        return None, True
    return current_line, False


def _collect_thread_roots(pulls_raw: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Return root comments (no in_reply_to_id) keyed by id, with empty replies lists."""
    roots: dict[int, dict[str, Any]] = {}
    for c in pulls_raw:
        if c.get("in_reply_to_id") is None:
            subject_type = c.get("subject_type")
            current_line, line_changed = _current_position(c)
            roots[c["id"]] = {
                "id": c["id"],
                "type": "pulls/comments",
                "url": c.get("html_url", ""),
                "author": _login_from_comment(c),
                "author_is_bot": _author_is_bot(c),
                "body": c["body"],
                "body_text": strip_markup(c["body"]),
                "created_at": c["created_at"],
                "updated_at": c["updated_at"],
                "path": c.get("path"),
                # a file-level comment is about the whole file, so any line GitHub reports for it is not a position
                "line": None if subject_type == "file" else c.get("line") or c.get("original_line"),
                "subject_type": subject_type,
                # GitHub nulls `line` once a later commit changes the commented line
                "outdated": subject_type != "file" and c.get("line") is None,
                "original_line": c.get("original_line"),
                "original_commit_id": c.get("original_commit_id"),
                "current_line": current_line,
                "line_changed": line_changed,
                "_ai_review": parse_ai_review_finding(c["body"]),
                "replies": [],
            }
    return roots


def _resolve_root_id(
    parent_id: int,
    roots: dict[int, dict[str, Any]],
    all_pulls: dict[int, dict[str, Any]],
) -> int | None:
    """Walk up the in_reply_to_id chain until a known root is found. Return None if broken."""
    root_id = parent_id
    seen: set[int] = set()
    while root_id not in roots and root_id not in seen:
        seen.add(root_id)
        parent = all_pulls.get(root_id)
        if parent is None:
            return None
        root_id = parent.get("in_reply_to_id", root_id)
    return root_id if root_id in roots else None


def _attach_replies(pulls_raw: list[dict[str, Any]], roots: dict[int, dict[str, Any]]) -> None:
    """Append each non-root comment as a reply on its thread root."""
    all_pulls: dict[int, dict[str, Any]] = {c["id"]: c for c in pulls_raw}
    for c in pulls_raw:
        parent_id = c.get("in_reply_to_id")
        if parent_id is None:
            continue
        root_id = _resolve_root_id(parent_id, roots, all_pulls)
        if root_id is None:
            continue
        roots[root_id]["replies"].append(_reply_entry(c))
    for t in roots.values():
        replies: list[dict[str, Any]] = t["replies"]
        replies.sort(key=lambda r: r["created_at"])


def _all_pulls_threads(pulls_raw: list[dict[str, Any]], resolved_urls: set[str]) -> list[dict[str, Any]]:
    """Group inline review comments into threads, each marked with whether it is resolved."""
    roots = _collect_thread_roots(pulls_raw)
    _attach_replies(pulls_raw, roots)
    return [{**t, "resolved": t["url"] in resolved_urls} for t in roots.values()]


def _marked_replies(
    issues_raw: list[dict[str, Any]], *, current_user: str, parse_marker: Callable[[str], int | None]
) -> dict[int, list[dict[str, Any]]]:
    """Map each answered id to the current user's top-level comments whose marker names it, oldest first.

    GitHub has no threads for top-level comments, so a reply to one (or to a review body) is a top-level comment
    carrying a marker with the answered id. `parse_marker` reads that id from a comment's body, or returns None for
    a comment without the marker; such comments, and every other user's, are left out.
    """
    replies: dict[int, list[dict[str, Any]]] = {}
    for c in issues_raw:
        if _login_from_comment(c) != current_user:
            continue
        replied_id = parse_marker(c["body"])
        if replied_id is not None:
            replies.setdefault(replied_id, []).append(_reply_entry(c))
    for chain in replies.values():
        chain.sort(key=lambda r: r["created_at"])
    return replies


def _all_flat_issues(
    issues_raw: list[dict[str, Any]], current_user: str, *, include_bot_comments: bool
) -> list[dict[str, Any]]:
    """Project top-level PR comments, leaving out the current user's own and, unless asked for, AI reviewers'.

    The current user's AI review findings are kept: they are posted under that account but still await a response.
    Their replies and verdicts are attached to the comment they answer instead.
    """
    replies = _marked_replies(issues_raw, current_user=current_user, parse_marker=parse_issue_comment_reply)
    flat: list[dict[str, Any]] = []
    for c in issues_raw:
        if is_bot_pr_body_comment(c):
            if not include_bot_comments:
                continue
        ai_review = parse_ai_review_finding(c["body"])
        if _login_from_comment(c) == current_user and ai_review is None:
            continue
        flat.append(
            {
                "id": c["id"],
                "type": "issues/comments",
                "url": c.get("html_url", ""),
                "author": _login_from_comment(c),
                "author_is_bot": _author_is_bot(c),
                "body": c["body"],
                "body_text": strip_markup(c["body"]),
                "created_at": c["created_at"],
                "updated_at": c["updated_at"],
                "path": None,
                "line": None,
                "subject_type": None,
                "outdated": False,
                "original_line": None,
                "original_commit_id": None,
                "current_line": None,
                "line_changed": None,
                "resolved": False,
                "_ai_review": ai_review,
                "replies": replies.get(c["id"], []),
            }
        )
    return flat


def _review_body_to_answer(*, review: dict[str, Any], current_user: str) -> bool:
    """Return whether someone else submitted the review with a body that says something, whatever it says.

    GitHub creates a review with an empty body around each reply in an inline thread, and a body of nothing but markup
    is as empty to a reader.
    """
    if review.get("submitted_at") is None:
        return False
    if _login_from_comment(review) == current_user:
        return False
    if strip_markup(review.get("body") or "") == "":
        return False
    return True


def _all_review_bodies(
    *,
    reviews_raw: list[dict[str, Any]],
    review_states: dict[str, ReviewState],
    issues_raw: list[dict[str, Any]],
    current_user: str,
) -> list[dict[str, Any]]:
    """Project each review body that holds something to answer, with the current user's replies to it."""
    replies = _marked_replies(issues_raw, current_user=current_user, parse_marker=parse_review_reply)
    entries: list[dict[str, Any]] = []
    for r in reviews_raw:
        if not _review_body_to_answer(review=r, current_user=current_user):
            continue
        entries.append(
            {
                "id": r["id"],
                "type": "pulls/reviews",
                "url": r.get("html_url", ""),
                "author": _login_from_comment(r),
                "author_is_bot": _author_is_bot(r),
                "body": r["body"],
                "body_text": strip_markup(r["body"]),
                "created_at": r["submitted_at"],
                "updated_at": review_states[r["html_url"]].updated_at,
                "path": None,
                "line": None,
                "subject_type": None,
                "outdated": False,
                "original_line": None,
                "original_commit_id": r.get("commit_id"),
                "current_line": None,
                "line_changed": None,
                "resolved": False,
                "_ai_review": None,
                "replies": replies.get(r["id"], []),
            }
        )
    return entries


def _ai_review_finding_comment_ids(comments_raw: list[dict[str, Any]]) -> dict[str, int]:
    """Map each AI review finding ID on the PR to the comment holding it, whether or not it is still open.

    Only thread roots and top-level comments can hold a finding, so replies are skipped.
    """
    comment_ids: dict[str, int] = {}
    for c in comments_raw:
        if c.get("in_reply_to_id") is not None:
            continue
        finding = parse_ai_review_finding(c["body"])
        if finding is not None:
            comment_ids[finding.finding_id] = c["id"]
    return comment_ids


def _with_ai_review(
    entries: list[dict[str, Any]], *, open_ids: set[int], finding_comment_ids: dict[str, int], current_user: str
) -> list[dict[str, Any]]:
    projected: list[dict[str, Any]] = []
    for e in entries:
        finding = e["_ai_review"]
        ai_review = None
        if finding is not None:
            related: list[dict[str, Any]] = []
            for related_id in finding.related_ids:
                comment_id = finding_comment_ids.get(related_id)
                related.append({"finding_id": related_id, "comment_id": comment_id, "open": comment_id in open_ids})
            ai_review = {
                "finding_id": finding.finding_id,
                "related": related,
                "status": _ai_review_status(e, current_user),
                "verdict_rounds": sum(1 for r in e["replies"] if r["ai_review_verdict"] is not None),
            }
        projected.append(
            {
                **{k: v for k, v in e.items() if k != "_ai_review"},
                "open": e["id"] in open_ids,
                "ai_review": ai_review,
                "to_read": _reply_to_read(thread=e, current_user=current_user),
            }
        )
    return projected


def fetch(
    *, owner: str, repo: str, pr_number: int, current_user: str, include_bot_comments: bool
) -> list[dict[str, Any]]:
    """Return every thread and top-level comment on the PR, each marked with whether it is actionable (`open`)."""
    # GitHub exposes two separate comment APIs for pull requests:
    #
    # - pulls/comments: inline review comments attached to specific lines of code.
    #   These can form threads — a root comment plus replies. Each reply carries
    #   an `in_reply_to_id` pointing to its parent.
    #   Resolved threads are excluded using GraphQL reviewThreads.isResolved, since
    #   the REST API does not expose thread resolution status. We use REST IDs for
    #   the thread structure because they are what the replies endpoint accepts.
    #
    # - issues/comments: general comments on the PR conversation (not tied to a
    #   line). These are flat — GitHub has no threading or resolved concept for them.
    #
    # - pulls/reviews: each review's own body, which can hold findings outside any
    #   inline thread (CodeRabbit's follow-ups, nitpicks and outside-diff comments).
    #   Flat like issues/comments. The current user marks one as read with a reaction;
    #   only GraphQL exposes that, and when a review was last changed.
    resolved_urls = fetch_resolved_html_urls(owner=owner, repo=repo, pr_number=pr_number)

    pulls_raw: list[dict[str, Any]] = gh_rest("api", f"repos/{owner}/{repo}/pulls/{pr_number}/comments", "--paginate")
    issues_raw: list[dict[str, Any]] = gh_rest("api", f"repos/{owner}/{repo}/issues/{pr_number}/comments", "--paginate")
    reviews_raw: list[dict[str, Any]] = gh_rest("api", f"repos/{owner}/{repo}/pulls/{pr_number}/reviews", "--paginate")
    # asked after the REST reviews, so a review submitted in between can't be missing here
    review_states = review_states_by_url(owner=owner, repo=repo, pr_number=pr_number)

    everything = (
        _all_pulls_threads(pulls_raw, resolved_urls)
        + _all_flat_issues(issues_raw, current_user, include_bot_comments=include_bot_comments)
        + _all_review_bodies(
            reviews_raw=reviews_raw, review_states=review_states, issues_raw=issues_raw, current_user=current_user
        )
    )
    open_ids = {e["id"] for e in everything if not e["resolved"] and not _addressed_by_current_user(e, current_user)}
    # an AI reviewer's top-level comment is a summary or an acknowledgement, with nothing to answer
    open_ids -= {c["id"] for c in issues_raw if is_bot_pr_body_comment(c)}
    marked_read_urls = {url for url, state in review_states.items() if state.marked_read}
    open_ids -= {r["id"] for r in reviews_raw if r["html_url"] in marked_read_urls}
    combined = _with_ai_review(
        everything,
        open_ids=open_ids,
        finding_comment_ids=_ai_review_finding_comment_ids(pulls_raw + issues_raw),
        current_user=current_user,
    )
    combined.sort(key=lambda x: x["created_at"])
    return combined


def select(
    entries: list[dict[str, Any]],
    *,
    all_entries: bool,
    needs_verification: bool,
    to_read: bool,
    thread_id: int | None,
) -> list[dict[str, Any]]:
    if thread_id is not None:
        return [e for e in entries if e["id"] == thread_id]
    if all_entries:
        return entries
    if to_read:
        return [e for e in entries if e["to_read"] is not None]
    if needs_verification:
        return [
            e
            for e in entries
            if not e["resolved"] and e["ai_review"] is not None and e["ai_review"]["status"] == "awaiting_verification"
        ]
    return [e for e in entries if e["open"]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _ = parser.add_argument("pr_number", help="PR number, with or without a leading #")
    selection = parser.add_mutually_exclusive_group()
    _ = selection.add_argument(
        "--needs-verification",
        action="store_true",
        help="list AI review findings whose latest reply from you has no verdict yet",
    )
    _ = selection.add_argument(
        "--thread", type=int, default=None, help="return only this thread or top-level comment, whatever its state"
    )
    _ = selection.add_argument(
        "--settled-by-reaction",
        action="store_true",
        help="list unresolved inline threads whose bot reviewer settled your last reply with a reaction",
    )
    _ = selection.add_argument(
        "--to-read",
        action="store_true",
        help="list resolved inline threads whose newest comment is someone else's reply after yours",
    )
    _ = selection.add_argument(
        "--all",
        action="store_true",
        help="list resolved and addressed threads and comments too, with their flags",
    )
    _ = parser.add_argument(
        "--include-bot-comments",
        action="store_true",
        help="with --all or --thread, also list AI reviewers' top-level comments (summaries, chat replies); never open",
    )
    pr = parse_pr_arguments(parser)
    args = pr.args

    def selected_comments_json() -> str:
        current_user = fetch_current_user_login()
        entries = fetch(
            owner=pr.owner,
            repo=pr.repo,
            pr_number=pr.pr_number,
            current_user=current_user,
            include_bot_comments=args.include_bot_comments,
        )
        if args.settled_by_reaction:
            comments = [
                e
                for e in _with_reply_reactions(entries, owner=pr.owner, repo=pr.repo, current_user=current_user)
                if e["settled_by_reaction"] is not None
            ]
        else:
            comments = _with_reply_reactions(
                select(
                    entries,
                    all_entries=args.all,
                    needs_verification=args.needs_verification,
                    to_read=args.to_read,
                    thread_id=args.thread,
                ),
                owner=pr.owner,
                repo=pr.repo,
                current_user=current_user,
            )
        return json.dumps(comments, indent=2)

    print_or_exit_on_gh_error(selected_comments_json)


if __name__ == "__main__":
    main()
