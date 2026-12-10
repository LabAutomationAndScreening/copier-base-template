import re
from pathlib import Path

import pytest
from faker import Faker

from .helpers import PROJECT_ROOT
from .helpers import SCRIPT_PATH_ROOT
from .helpers import run_copier_task

_SCRIPT_PATH = SCRIPT_PATH_ROOT / "remove_matching_lines.py"
_COPIER_CONFIGS = (PROJECT_ROOT / "copier.yaml", PROJECT_ROOT / "template" / "copier.yml.jinja-base")


def _configured_line_regex() -> str:
    """Return the --line-regex both copier configs pass this task.

    Reading it from copier.yaml and template/copier.yml.jinja-base, rather than restating it, makes these tests check the
    pattern child templates and projects really get, and fail if the two configs drift apart.
    """
    regexes = [
        match
        for config in _COPIER_CONFIGS
        for match in re.findall(
            r"remove_matching_lines\.py' \\\n\s+--line-regex '([^']*)'", config.read_text(encoding="utf-8")
        )
    ]
    assert len(regexes) == len(_COPIER_CONFIGS)
    assert len(set(regexes)) == 1
    regex = regexes[0]
    assert isinstance(regex, str)
    return regex


def _scripts_coverage_line() -> str:
    lines = [
        line
        for line in (PROJECT_ROOT / "pytest.ini").read_text(encoding="utf-8").splitlines()
        if "--cov=.config/taskfiles/scripts" in line
    ]
    assert len(lines) == 1
    return lines[0]


class TestRemoveMatchingLinesViaSubprocess:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.faker = faker
        self.target_file = tmp_path / f"{faker.word()}.ini"

    def test_When_one_line_matches__Then_only_that_line_is_removed(self):
        lines_before = [self.faker.sentence() for _ in range(3)]
        lines_after = [self.faker.sentence() for _ in range(3)]
        _ = self.target_file.write_text(
            "\n".join([*lines_before, _scripts_coverage_line(), *lines_after]) + "\n", encoding="utf-8"
        )

        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", _configured_line_regex()
        )

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_text(encoding="utf-8") == "\n".join([*lines_before, *lines_after]) + "\n"

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param("    # --cov=.config/taskfiles/scripts", id="commented-out"),
            pytest.param("    --cov=.config/taskfiles/scripts/sub_folder", id="a-folder-inside-it"),
        ],
    )
    def test_When_a_line_only_resembles_the_scripts_coverage_line__Then_it_is_kept(self, line: str):
        content = f"{self.faker.sentence()}\n{line}\n{self.faker.sentence()}\n"
        _ = self.target_file.write_text(content, encoding="utf-8")

        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", _configured_line_regex()
        )

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_text(encoding="utf-8") == content
