from pathlib import Path

import pytest
from faker import Faker

from .helpers import SCRIPT_PATH_ROOT
from .helpers import run_copier_task

_SCRIPT_PATH = SCRIPT_PATH_ROOT / "remove_matching_lines.py"
_SCRIPTS_COVERAGE_LINE = "    --cov=.config/taskfiles/scripts"
_SCRIPTS_COVERAGE_LINE_REGEX = r"^\s+--cov=\.config/taskfiles/scripts\s*$"


class TestRemoveMatchingLinesViaSubprocess:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.faker = faker
        self.target_file = tmp_path / f"{faker.word()}.ini"

    def test_When_one_line_matches__Then_only_that_line_is_removed(self):
        lines_before = [self.faker.sentence() for _ in range(3)]
        lines_after = [self.faker.sentence() for _ in range(3)]
        _ = self.target_file.write_text(
            "\n".join([*lines_before, _SCRIPTS_COVERAGE_LINE, *lines_after]) + "\n", encoding="utf-8"
        )

        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", _SCRIPTS_COVERAGE_LINE_REGEX
        )

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_text(encoding="utf-8") == "\n".join([*lines_before, *lines_after]) + "\n"
