#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# ///
"""Find the beads that name a PR's branch, the PR, or one of the PR's own commits, for the review-open-pr skill.

Usage:
  find_beads.py <pr> --branch <headRefName> --base-branch <baseRefName> --commit <reviewed commit> --base <reviewed base> [--checkout PATH]

Run it from the repo the PR belongs to, or pass --checkout with a checkout of that repo: git and gh then act on the
checkout, while the beads are still the current directory's, where the work on another repo's PR is tracked.
It prints JSON:
  {
    "beads_available": <bool>,
    "beads_error": null | "<why the bead database couldn't be read: bd isn't installed, or `bd list` failed or timed out>",
    "own_commits": ["<full sha>", ...],
    "stacked_on": [{"pr": <number>, "head": "<full sha>"}, ...],
    "matches": [
      {"id", "title", "status", "issue_type", "parent", "description", "notes", "close_reason",
       "matched": [{"term": "<what matched>", "kind": "branch" | "pr" | "commit", "field": "<bead field>",
                    "context": "<the text around the match>"}, ...]}
    ]
  }

`own_commits` are the PR's own commits, merge commits included (a bead may cite the merge that brought in its work):
those between the reviewed base and the reviewed commit, less every commit reached by a merged PR's head that lies in
that range. Such a head belongs to a PR this branch was stacked on that has
since been squash-merged: the squash put new commits on the base, so the stacked-on PR's own commits never became part
of the base's history. `stacked_on` lists those PRs. Only the 100 most recently merged PRs into the base branch are
checked.

A bead matches when its title, description, notes or close reason holds, ignoring case as `bd list`'s own filters do:
  - the branch name, not as part of a longer name (`feature` doesn't match `feature--layer`);
  - `PR #<pr>`, not followed by another digit (`PR #85` doesn't match `PR #850`). With --checkout, `OWNER/NAME#<pr>` or
    the PR's URL instead, since a bare `PR #<pr>` in these beads means the current repo's own PR of that number;
  - the first seven characters of one of the PR's own commits, not preceded by another hex digit.

Which match is the PR's ticket, and which only mentions the PR, is for the caller to decide: `matched` gives the
evidence. A bead that names one of the PR's commits only as the point another branch started from is not its ticket.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent / "pr-comments"))
from utils import enter_checkout
from utils import gh_rest
from utils import owner_repo_from_remote

SHORT_SHA_LENGTH = 7
MERGED_PR_LIMIT = 100
CONTEXT_CHARACTERS = 80
SEARCHED_FIELDS = ("title", "description", "notes", "close_reason")
GIT_TIMEOUT_SECONDS = 60
BD_TIMEOUT_SECONDS = 60


def _git_lines(*args: str) -> list[str]:
    result = subprocess.run(  # noqa: S603 — git is the only executable, and every value is passed as a separate argument
        ["git", *args],  # noqa: S607 — git is found on PATH like every other skill script's tools
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    lines: list[str] = []
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped:
            lines.append(stripped)
    return lines


def stacked_on_prs(*, base_branch: str, base: str, commit: str, other_repo: str | None) -> list[dict[str, Any]]:
    in_range = set(_git_lines("log", "--format=%H", f"{base}..{commit}"))
    list_merged = [
        "pr",
        "list",
        "--state",
        "merged",
        "--base",
        base_branch,
        "--limit",
        str(MERGED_PR_LIMIT),
        "--json",
        "number,headRefOid",
    ]
    if other_repo is not None:
        # in a checkout with several remotes, gh's own choice can be another repo than origin
        list_merged.extend(["--repo", other_repo])
    merged = gh_rest(*list_merged)
    return [{"pr": pr["number"], "head": pr["headRefOid"]} for pr in merged if pr["headRefOid"] in in_range]


def own_commits(*, base: str, commit: str, stacked_on: list[dict[str, Any]]) -> list[str]:
    args = ["log", "--format=%H", f"{base}..{commit}"]
    if stacked_on:
        args.append("--not")
        args.extend(pr["head"] for pr in stacked_on)
    return _git_lines(*args)


def read_beads() -> tuple[list[dict[str, Any]] | None, str | None]:
    try:
        result = subprocess.run(
            ["bd", "list", "--all", "--limit", "0", "--json"],  # noqa: S607 — bd is found on PATH, as the skill runs it
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=BD_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        return None, "bd isn't installed"
    except subprocess.TimeoutExpired:
        return None, f"`bd list` didn't finish within {BD_TIMEOUT_SECONDS} seconds"
    if result.returncode != 0:
        return None, f"`bd list` failed with exit status {result.returncode}: {result.stderr.strip()}"
    output = result.stdout.strip()
    if not output:
        return [], None
    return json.loads(output), None


def search_patterns(
    *, branch: str, pr: int, commits: list[str], other_repo: str | None
) -> list[tuple[str, str, re.Pattern[str]]]:
    if other_repo is None:
        pr_term = f"PR #{pr}"
        pr_pattern = rf"PR #{pr}(?!\d)"
    else:
        pr_term = f"{other_repo}#{pr}"
        pr_pattern = rf"(?<![\w.-]){re.escape(other_repo)}(?:#|/pull/){pr}(?!\d)"
    patterns: list[tuple[str, str, re.Pattern[str]]] = [
        ("branch", branch, re.compile(rf"(?<![\w./-]){re.escape(branch)}(?![\w/-]|\.\w)", re.IGNORECASE)),
        ("pr", pr_term, re.compile(pr_pattern, re.IGNORECASE)),
    ]
    for sha in commits:
        short = sha[:SHORT_SHA_LENGTH]
        patterns.append(("commit", short, re.compile(rf"(?<![0-9a-f]){short}", re.IGNORECASE)))
    return patterns


def _context(text: str, match: re.Match[str]) -> str:
    start = max(match.start() - CONTEXT_CHARACTERS, 0)
    end = min(match.end() + CONTEXT_CHARACTERS, len(text))
    return " ".join(text[start:end].split())


def find_matches(beads: list[dict[str, Any]], patterns: list[tuple[str, str, re.Pattern[str]]]) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for bead in beads:
        matched: list[dict[str, str]] = []
        for field in SEARCHED_FIELDS:
            text = bead.get(field)
            if not text:
                continue
            for kind, term, pattern in patterns:
                found = pattern.search(text)
                if found is None:
                    continue
                matched.append({"term": term, "kind": kind, "field": field, "context": _context(text, found)})
        if not matched:
            continue
        entry: dict[str, Any] = {}
        for key in ("id", "title", "status", "issue_type", "parent", *SEARCHED_FIELDS[1:]):
            entry[key] = bead.get(key)
        entry["matched"] = matched
        matches.append(entry)
    return matches


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _ = parser.add_argument("pr", type=int)
    _ = parser.add_argument("--branch", required=True, help="the PR's headRefName")
    _ = parser.add_argument("--base-branch", required=True, help="the PR's baseRefName")
    _ = parser.add_argument("--commit", required=True, help="the reviewed commit")
    _ = parser.add_argument("--base", required=True, help="the reviewed base")
    _ = parser.add_argument("--checkout", type=Path, default=None, help="a checkout of the PR's repo, if not this one")
    args = parser.parse_args()

    beads, error = read_beads()
    other_repo: str | None = None
    if args.checkout is not None:
        enter_checkout(args.checkout)
        other_repo = "/".join(owner_repo_from_remote())
    stacked = stacked_on_prs(base_branch=args.base_branch, base=args.base, commit=args.commit, other_repo=other_repo)
    commits = own_commits(base=args.base, commit=args.commit, stacked_on=stacked)
    matches: list[dict[str, Any]] = []
    if beads is not None:
        matches = find_matches(
            beads, search_patterns(branch=args.branch, pr=args.pr, commits=commits, other_repo=other_repo)
        )
    output = {
        "beads_available": beads is not None,
        "beads_error": error,
        "own_commits": commits,
        "stacked_on": stacked,
        "matches": matches,
    }
    print(json.dumps(output, indent=2))  # noqa: T201 — the JSON on stdout is the script's output
    return 0


if __name__ == "__main__":
    sys.exit(main())
