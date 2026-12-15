#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# ///
"""Mark a review's own body as read, for the pr-comments skill.

Usage:
  mark_read.py <pr_number> --review <review id> [--repo OWNER/NAME | --checkout PATH]

read.py lists every non-empty review body as open until the current user replies to it or reacts to the review with a
thumbs up. This adds that reaction, for a body that was read and has nothing in it to answer, such as a bot's summary
of its inline threads, so the PR doesn't gain a comment for each one. A body with something to answer gets a reply from
post.py instead.

Prints `Marked read: <review url>`. GitHub keeps one reaction of a kind per user, so running it again changes nothing
and prints the same. A review that isn't on the PR is refused with gh's error, before anything is changed.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from utils import REVIEW_READ_REACTION
from utils import gh_graphql
from utils import gh_rest
from utils import parse_pr_arguments
from utils import print_or_exit_on_gh_error

# REST has no reactions endpoint for reviews
_ADD_REACTION_MUTATION = """
mutation($reviewId: ID!, $content: ReactionContent!) {
  addReaction(input: {subjectId: $reviewId, content: $content}) {
    reaction {
      content
    }
  }
}
"""


def mark_read(*, owner: str, repo: str, pr_number: int, review_id: int) -> str:
    review = gh_rest("api", f"repos/{owner}/{repo}/pulls/{pr_number}/reviews/{review_id}")
    _ = gh_graphql(_ADD_REACTION_MUTATION, {"reviewId": review["node_id"], "content": REVIEW_READ_REACTION})
    return f"Marked read: {review['html_url']}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _ = parser.add_argument("pr_number", help="PR number, with or without a leading #")
    _ = parser.add_argument("--review", type=int, required=True, help="the review's ID, as read.py gives it")
    pr = parse_pr_arguments(parser)
    print_or_exit_on_gh_error(
        lambda: mark_read(owner=pr.owner, repo=pr.repo, pr_number=pr.pr_number, review_id=pr.args.review)
    )


if __name__ == "__main__":
    main()
