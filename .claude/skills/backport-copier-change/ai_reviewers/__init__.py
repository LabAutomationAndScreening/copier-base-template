"""AI review agents that analyze PRs on their own, one module per agent: what pausing one and naming its check run take.

Whether an agent has reviewed a PR's head is the wait-for-ai-review task's to say
(.config/taskfiles/scripts/wait_for_ai_review.py), which knows its reviewers itself, so supporting another agent takes a
change there too.

Each module defines:

  NAME          the name used on the command line and in output
  CONFIG_FILES  repo-relative paths; the agent counts as enabled when any of them exists
  LOGIN         a regex matching the agent's GitHub login
  APP_SLUG      the slug of the agent's GitHub App, which its check runs carry
  PAUSE_COMMAND the PR comment that stops the agent reviewing the PR's later pushes
  confirms_pause(comment_body) -> bool
                whether a comment by the agent, posted or edited after PAUSE_COMMAND, says reviews are paused. The one
                place where an agent's wording is matched: a pause shows nowhere else before the next push
  ignored(pr_body) -> bool
                whether the PR's description tells the agent to skip the PR

To support another agent, add a module and list it in REVIEWERS.
"""

from types import ModuleType

from . import coderabbit

REVIEWERS: tuple[ModuleType, ...] = (coderabbit,)
