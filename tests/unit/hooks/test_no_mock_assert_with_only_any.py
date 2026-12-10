import re

import pytest
from faker import Faker

from .helpers import pre_commit_hook

_HOOK_ID = "no-mock-assert-with-only-any"
_SUPPRESSION = "# lint-ignore: no-mock-assert-with-only-any #"
# named, so this file's own text holds no all-ANY assertion for the hook to flag
_ASSERT_METHOD = "assert_called_once_with"


def _hook_pattern() -> re.Pattern[str]:
    hook = pre_commit_hook(hook_id=_HOOK_ID)
    assert hook["language"] == "pygrep"
    # pygrep compiles a --multiline hook's entry with these flags and searches the whole file with it
    assert hook["args"] == ["--multiline"]
    entry = hook["entry"]
    assert isinstance(entry, str)
    return re.compile(entry, re.MULTILINE | re.DOTALL)


class TestNoMockAssertWithOnlyAnyHook:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker):
        self.call = f"{faker.word()}.{_ASSERT_METHOD}(ANY)"
        self.reason = faker.sentence()
        self.word = faker.word()

    def test_When_a_call_asserts_only_ANY_without_a_suppression__Then_the_hook_flags_it(self):
        source = f"    {self.call}\n"

        flagged = _hook_pattern().search(source) is not None

        assert flagged

    def test_When_the_suppression_gives_a_reason__Then_the_hook_passes_the_call(self):
        source = f"    {self.call}  {_SUPPRESSION} {self.reason}\n"

        flagged = _hook_pattern().search(source) is not None

        assert not flagged

    def test_When_the_suppressions_reason_is_one_word__Then_the_hook_flags_the_call(self):
        source = f"    {self.call}  {_SUPPRESSION} {self.word}\n"

        flagged = _hook_pattern().search(source) is not None

        assert flagged
