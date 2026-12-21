import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import coverage
import pytest
from faker import Faker

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_COVERAGE_CONFIG = _PROJECT_ROOT / ".config" / ".coveragerc"
_FUNCTION_BODY_LINE = 2
_IF_LINE = 2
_LINE_AFTER_THE_IF_BLOCK = 4


def _missing_and_excluded_lines(module: Path) -> tuple[list[int], list[int]]:
    """Return the module's missing and excluded lines as the repo's coverage config classifies them.

    Nothing is run: coverage only parses the module, so every statement it doesn't exclude counts as missing.
    """
    analysis = coverage.Coverage(data_file=None, config_file=str(_COVERAGE_CONFIG)).analysis2(str(module))
    _, _, excluded, missing, _ = analysis
    return missing, excluded


def _coverage_report(module: Path) -> dict[str, dict[str, object]]:
    data_file = module.with_suffix(".coverage")
    report_file = module.with_suffix(".json")
    rcfile = f"--rcfile={_COVERAGE_CONFIG}"
    _ = subprocess.run(  # noqa: S603 # runs coverage on a module the test wrote
        [sys.executable, "-m", "coverage", "run", rcfile, f"--data-file={data_file}", str(module)],
        check=True,
        cwd=module.parent,
    )
    # the config's patch = subprocess has every process write its own data file, so they are combined first
    _ = subprocess.run(  # noqa: S603 # merges the coverage data written just above
        [sys.executable, "-m", "coverage", "combine", rcfile, f"--data-file={data_file}"],
        check=True,
        cwd=module.parent,
    )
    _ = subprocess.run(  # noqa: S603 # reads back the coverage data written just above
        [sys.executable, "-m", "coverage", "json", rcfile, f"--data-file={data_file}", "-o", str(report_file)],
        check=False,  # the json command exits non-zero when the module falls short of the config's fail_under
        cwd=module.parent,
    )
    files = json.loads(report_file.read_text(encoding="utf-8"))["files"]
    assert isinstance(files, dict)
    return files


def _missing_branches(module: Path) -> list[list[int]]:
    missing_branches = _coverage_report(module)[module.name]["missing_branches"]
    assert isinstance(missing_branches, list)
    return missing_branches


class TestCoverageConfigExclusions:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.reason = faker.sentence()
        self.word = faker.word()
        self.other_word = faker.word()
        self.module = tmp_path / f"module_{uuid4().hex[:8]}.py"
        self.function_name = f"function_{uuid4().hex[:8]}"

    def _write_function_whose_body_carries(self, comment: str) -> None:
        _ = self.module.write_text(f"def {self.function_name}():\n    return 1  {comment}\n", encoding="utf-8")

    def _write_function_whose_if_is_always_true_and_carries(self, comment: str) -> None:
        _ = self.module.write_text(
            f"def {self.function_name}(flag):\n"
            f"    if flag:  {comment}\n"
            "        return 1\n"
            "    return 2\n"
            f"{self.function_name}(True)\n",
            encoding="utf-8",
        )

    def test_When_a_no_cover_pragma_is_followed_by_its_reason__Then_its_line_is_excluded(self):
        self._write_function_whose_body_carries(f"# pragma: no cover # {self.reason}")

        missing, excluded = _missing_and_excluded_lines(self.module)

        assert _FUNCTION_BODY_LINE in excluded
        assert _FUNCTION_BODY_LINE not in missing

    def test_When_a_no_cover_pragmas_reason_is_led_by_a_non_ascii_space__Then_its_line_is_excluded(self):
        self._write_function_whose_body_carries(f"# pragma: no cover # \u3000{self.reason}")

        missing, excluded = _missing_and_excluded_lines(self.module)

        assert _FUNCTION_BODY_LINE in excluded
        assert _FUNCTION_BODY_LINE not in missing

    @pytest.mark.parametrize(
        "pragma",
        [
            pytest.param("# pragma: no cover", id="no-cover-without-a-reason"),
            pytest.param("# pragma: no cover # ", id="no-cover-with-an-empty-reason"),
            pytest.param("# pragma: no cover # ...", id="no-cover-with-a-reason-of-no-words"),
            pytest.param("# pragma: no cover # {word}", id="no-cover-with-a-one-word-reason"),
            pytest.param("# pragma: no cover # {word}'s", id="no-cover-with-a-one-word-reason-holding-an-apostrophe"),
            pytest.param("# pragma: no cover # {word}-{other_word}", id="no-cover-with-a-hyphenated-one-word-reason"),
            pytest.param("# pragma: no cover # naïve", id="no-cover-with-a-one-word-reason-holding-a-non-ascii-letter"),
            pytest.param("# pragma: no cover # 到達 不能", id="no-cover-whose-reason-has-no-ascii-word"),
        ],
    )
    def test_When_a_no_cover_pragma_is_malformed__Then_its_line_is_not_excluded(self, pragma: str):
        self._write_function_whose_body_carries(pragma.format(word=self.word, other_word=self.other_word))

        missing, excluded = _missing_and_excluded_lines(self.module)

        assert _FUNCTION_BODY_LINE in missing
        assert _FUNCTION_BODY_LINE not in excluded

    def test_When_a_file_carries_an_exclude_file_pragma_with_its_reason__Then_none_of_its_lines_is_missing(self):
        _ = self.module.write_text(
            f"def {self.function_name}():\n    return 1\n# pragma: exclude file # {self.reason}\n", encoding="utf-8"
        )

        missing, _ = _missing_and_excluded_lines(self.module)

        assert missing == []

    @pytest.mark.parametrize(
        "pragma",
        [
            pytest.param("# pragma: exclude file", id="exclude-file-without-a-reason"),
            pytest.param("# pragma: exclude file # ", id="exclude-file-with-an-empty-reason"),
            pytest.param("# pragma: exclude file # ...", id="exclude-file-with-a-reason-of-no-words"),
            pytest.param("# pragma: exclude file # {word}", id="exclude-file-with-a-one-word-reason"),
            pytest.param(
                "# pragma: exclude file # {word}'s", id="exclude-file-with-a-one-word-reason-holding-an-apostrophe"
            ),
            pytest.param(
                "# pragma: exclude file # {word}-{other_word}", id="exclude-file-with-a-hyphenated-one-word-reason"
            ),
            pytest.param(
                "# pragma: exclude file # naïve", id="exclude-file-with-a-one-word-reason-holding-a-non-ascii-letter"
            ),
            pytest.param("# pragma: exclude file # 到達 不能", id="exclude-file-whose-reason-has-no-ascii-word"),
        ],
    )
    def test_When_a_files_exclude_file_pragma_is_malformed__Then_its_lines_are_still_missing(self, pragma: str):
        _ = self.module.write_text(
            f"def {self.function_name}():\n    return 1\n{pragma.format(word=self.word, other_word=self.other_word)}\n",
            encoding="utf-8",
        )

        missing, _ = _missing_and_excluded_lines(self.module)

        assert missing == [1, 2]

    def test_When_a_branch_never_taken_carries_a_no_branch_pragma_with_its_reason__Then_no_branch_is_missing(self):
        self._write_function_whose_if_is_always_true_and_carries(f"# pragma: no branch # {self.reason}")

        missing_branches = _missing_branches(self.module)

        assert missing_branches == []

    @pytest.mark.parametrize(
        "pragma",
        [
            pytest.param("# pragma: no branch", id="no-branch-without-a-reason"),
            pytest.param("# pragma: no branch # ", id="no-branch-with-an-empty-reason"),
            pytest.param("# pragma: no branch # ...", id="no-branch-with-a-reason-of-no-words"),
            pytest.param("# pragma: no branch # {word}", id="no-branch-with-a-one-word-reason"),
            pytest.param("# pragma: no branch # {word}'s", id="no-branch-with-a-one-word-reason-holding-an-apostrophe"),
            pytest.param("# pragma: no branch # {word}-{other_word}", id="no-branch-with-a-hyphenated-one-word-reason"),
            pytest.param(
                "# pragma: no branch # naïve", id="no-branch-with-a-one-word-reason-holding-a-non-ascii-letter"
            ),
            pytest.param("# pragma: no branch # 到達 不能", id="no-branch-whose-reason-has-no-ascii-word"),
        ],
    )
    def test_When_a_branch_never_taken_carries_a_malformed_no_branch_pragma__Then_the_branch_is_still_missing(
        self, pragma: str
    ):
        self._write_function_whose_if_is_always_true_and_carries(
            pragma.format(word=self.word, other_word=self.other_word)
        )

        missing_branches = _missing_branches(self.module)

        assert missing_branches == [[_IF_LINE, _LINE_AFTER_THE_IF_BLOCK]]

    def test_When_a_block_is_guarded_by_typing_dot_TYPE_CHECKING__Then_its_body_is_excluded(self):
        _ = self.module.write_text("import typing\nif typing.TYPE_CHECKING:\n    import os\n", encoding="utf-8")

        _, excluded = _missing_and_excluded_lines(self.module)

        assert excluded == [2, 3]

    def test_When_a_function_body_is_only_an_ellipsis__Then_that_line_is_excluded(self):
        _ = self.module.write_text(f"def {self.function_name}():\n    ...\n", encoding="utf-8")

        missing, excluded = _missing_and_excluded_lines(self.module)

        assert _FUNCTION_BODY_LINE in excluded
        assert _FUNCTION_BODY_LINE not in missing

    def test_When_a_measured_module_runs_another_as_a_subprocess__Then_the_other_modules_lines_are_covered(self):
        child = self.module.with_name(f"child_{uuid4().hex[:8]}.py")
        _ = child.write_text(f"def {self.function_name}():\n    return 1\n{self.function_name}()\n", encoding="utf-8")
        _ = self.module.write_text(
            f"import subprocess\nimport sys\nsubprocess.run([sys.executable, {str(child)!r}], check=True)\n",
            encoding="utf-8",
        )

        report = _coverage_report(self.module)

        assert child.name in report
        assert report[child.name]["missing_lines"] == []
