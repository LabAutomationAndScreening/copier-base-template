import re

import pytest
from faker import Faker

from .helpers import pre_commit_hook

_HOOK_ID = "coverage-pragma-needs-reason"


def _hook_flags(line: str) -> bool:
    hook = pre_commit_hook(hook_id=_HOOK_ID)
    assert hook["language"] == "pygrep"
    # pygrep compiles the entry of a hook given no args just like this, as bytes, and searches each line with it
    assert "args" not in hook
    entry = hook["entry"]
    assert isinstance(entry, str)
    return re.compile(entry.encode()).search(line.encode()) is not None


class TestCoveragePragmaNeedsReasonHookFiles:
    def test_When_pre_commit_selects_files_for_the_hook__Then_one_inside_a_nested_tests_folder_is_excluded(
        self, faker: Faker
    ):
        path = f"{faker.word()}/tests/{faker.word()}/test_{faker.word()}.py"

        exclude = pre_commit_hook(hook_id=_HOOK_ID)["exclude"]
        assert isinstance(exclude, str)

        excluded = re.search(exclude, path) is not None

        assert excluded


class TestCoveragePragmaNeedsReasonHook:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker):
        self.code = f"{faker.word()} = {faker.pyint()}"
        self.reason = faker.sentence()
        self.word = faker.word()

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

        flagged = _hook_flags(line)

        assert not flagged

    @pytest.mark.parametrize(
        "pragma",
        [
            pytest.param("# pragma: no cover", id="no-cover-without-a-reason"),
            pytest.param("# pragma: no cover # ", id="no-cover-with-an-empty-reason"),
            pytest.param("# pragma: no cover # ...", id="no-cover-with-a-reason-of-no-words"),
            pytest.param("# pragma: no cover # {word}", id="no-cover-with-a-one-word-reason"),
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
        line = f"{self.code}  {pragma.format(reason=self.reason, word=self.word)}"

        flagged = _hook_flags(line)

        assert flagged

    @pytest.mark.parametrize(
        ("reason", "expected_flagged"),
        [
            pytest.param("到達 不能", True, id="non-ascii-words-are-no-words"),
            pytest.param("naïve", False, id="a-non-ascii-letter-splits-a-word"),
        ],
    )
    def test_When_a_reason_holds_non_ascii_letters__Then_only_ascii_letters_count_as_word_characters(
        self, reason: str, expected_flagged: bool
    ):
        line = f"{self.code}  # pragma: no cover # {reason}"

        flagged = _hook_flags(line)

        assert flagged is expected_flagged
