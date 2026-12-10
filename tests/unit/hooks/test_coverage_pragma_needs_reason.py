import re

import pytest
import yaml
from faker import Faker

from .helpers import PROJECT_ROOT

_HOOK_ID = "coverage-pragma-needs-reason"


def _hook() -> dict[str, str]:
    config = yaml.safe_load((PROJECT_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = [hook for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == _HOOK_ID]
    assert len(hooks) == 1
    hook = hooks[0]
    assert isinstance(hook, dict)
    return hook


def _hook_pattern() -> re.Pattern[str]:
    """Return the hook's entry compiled as pygrep compiles it, which only holds while the hook passes pygrep no args."""
    hook = _hook()
    assert hook["language"] == "pygrep"
    assert "args" not in hook
    return re.compile(hook["entry"])


class TestCoveragePragmaNeedsReasonHookFiles:
    def test_When_pre_commit_selects_files_for_the_hook__Then_one_inside_a_nested_tests_folder_is_excluded(
        self, faker: Faker
    ):
        path = f"{faker.word()}/tests/{faker.word()}/test_{faker.word()}.py"

        excluded = re.search(_hook()["exclude"], path) is not None

        assert excluded


class TestCoveragePragmaNeedsReasonHook:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker):
        self.code = f"{faker.word()} = {faker.pyint()}"
        self.reason = faker.sentence()

    @pytest.mark.parametrize(
        "pragma",
        [
            pytest.param("# pragma: no cover", id="no-cover"),
            pytest.param("# pragma: no branch", id="no-branch"),
            pytest.param("# pragma: exclude file", id="exclude-file"),
        ],
    )
    def test_When_a_pragma_is_followed_by_its_reason__Then_the_hook_passes_the_line(self, pragma: str):
        line = f"{self.code}  {pragma} # {self.reason}"

        flagged = _hook_pattern().search(line) is not None

        assert not flagged

    @pytest.mark.parametrize(
        "pragma",
        [
            pytest.param("# pragma: no cover", id="no-cover-without-a-reason"),
            pytest.param("# pragma: no cover # ", id="no-cover-with-an-empty-reason"),
            pytest.param("# pragma: no cover # ...", id="no-cover-with-a-reason-of-no-words"),
            pytest.param("# pragma: no branch", id="no-branch-without-a-reason"),
            pytest.param("# pragma: exclude file", id="exclude-file-without-a-reason"),
            pytest.param("# pragma:no cover # {reason}", id="no-space-after-the-colon"),
            pytest.param("# PRAGMA: NO COVER # {reason}", id="upper-case"),
            pytest.param("#pragma: no cover # {reason}", id="no-space-after-the-hash"),
            pytest.param("# pragma no cover # {reason}", id="no-colon"),
            pytest.param("# pragma: nocover # {reason}", id="no-space-inside-the-keyword"),
        ],
    )
    def test_When_a_line_carries_a_malformed_pragma__Then_the_hook_flags_it(self, pragma: str):
        line = f"{self.code}  {pragma.format(reason=self.reason)}"

        flagged = _hook_pattern().search(line) is not None

        assert flagged
