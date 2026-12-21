import re

import pytest
from faker import Faker

from .helpers import pre_commit_hook

_HOOK_ID = "no-mock-assert-with-only-any"
_SUPPRESSION = "# lint-ignore: no-mock-assert-with-only-any #"
# named, so this file's own text holds no all-ANY assertion for the hook to flag
_ASSERT_METHOD = "assert_called_once_with"
# each place a comment can sit inside an all-ANY assertion spread over several lines
_MULTI_LINE_CALLS_WITH_A_COMMENT = [
    pytest.param("    {mock}.{method}(  {comment}\n        ANY,\n    )\n", id="after-the-opening-parenthesis"),
    pytest.param("    {mock}.{method}(\n        ANY  {comment}\n    )\n", id="after-the-last-ANY"),
    pytest.param("    {mock}.{method}(\n        ANY,  {comment}\n    )\n", id="after-an-ANY-and-its-comma"),
]


def _hook_flags(source: str) -> bool:
    hook = pre_commit_hook(hook_id=_HOOK_ID)
    assert hook["language"] == "pygrep"
    # pygrep compiles a --multiline hook's entry as bytes with these flags and searches the whole file with it
    assert hook["args"] == ["--multiline"]
    entry = hook["entry"]
    assert isinstance(entry, str)
    return re.compile(entry.encode(), re.MULTILINE | re.DOTALL).search(source.encode()) is not None


class TestNoMockAssertWithOnlyAnyHook:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker):
        self.call = f"{faker.word()}.{_ASSERT_METHOD}(ANY)"
        self.reason = faker.sentence()
        self.word = faker.word()
        self.other_word = faker.word()

    def test_When_a_call_asserts_only_ANY_without_a_suppression__Then_the_hook_flags_it(self):
        source = f"    {self.call}\n"

        flagged = _hook_flags(source)

        assert flagged

    def test_When_the_suppression_gives_a_reason__Then_the_hook_passes_the_call(self):
        source = f"    {self.call}  {_SUPPRESSION} {self.reason}\n"

        flagged = _hook_flags(source)

        assert not flagged

    @pytest.mark.parametrize(
        "reason",
        [
            pytest.param("{word}", id="a-plain-word"),
            pytest.param("{word}'s", id="a-word-holding-an-apostrophe"),
            pytest.param("{word}-{other_word}", id="a-hyphenated-word"),
            pytest.param("naïve", id="a-word-holding-a-non-ascii-letter"),
        ],
    )
    def test_When_the_suppressions_reason_is_one_word__Then_the_hook_flags_the_call(self, reason: str):
        source = f"    {self.call}  {_SUPPRESSION} {reason.format(word=self.word, other_word=self.other_word)}\n"

        flagged = _hook_flags(source)

        assert flagged

    @pytest.mark.parametrize("source", _MULTI_LINE_CALLS_WITH_A_COMMENT)
    def test_When_a_suppression_inside_a_multi_line_call_gives_a_reason__Then_the_hook_passes_the_call(
        self, source: str
    ):
        comment = f"{_SUPPRESSION} {self.reason}"

        flagged = _hook_flags(source.format(mock=self.word, method=_ASSERT_METHOD, comment=comment))

        assert not flagged

    @pytest.mark.parametrize("source", _MULTI_LINE_CALLS_WITH_A_COMMENT)
    def test_When_a_suppression_inside_a_multi_line_call_gives_a_hyphenated_one_word_reason__Then_the_hook_flags_the_call(
        self, source: str
    ):
        comment = f"{_SUPPRESSION} {self.word}-{self.other_word}"

        flagged = _hook_flags(source.format(mock=self.word, method=_ASSERT_METHOD, comment=comment))

        assert flagged
