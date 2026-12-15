import re

NAME = "coderabbit"
CONFIG_FILES = (".coderabbit.yaml", ".coderabbit.yml")
LOGIN = re.compile(r"^coderabbitai(\[bot\])?$", re.IGNORECASE)
APP_SLUG = "coderabbitai"

# the same rule as the wait-for-ai-review task's _REVIEWER_OPT_OUT
_IGNORE = re.compile(r"@coderabbitai\s+ignore\b", re.IGNORECASE)
PAUSE_COMMAND = "@coderabbitai pause"
# its chat reply to the command, and the note it puts atop its summary comment while reviews are paused
_PAUSED = re.compile(r"Reviews paused|pause automatic reviews", re.IGNORECASE)


def confirms_pause(body: str) -> bool:
    return _PAUSED.search(body) is not None


def ignored(pr_body: str) -> bool:
    """Return whether the PR's description tells CodeRabbit to skip the PR, which it then does without a word."""
    return _IGNORE.search(pr_body) is not None
