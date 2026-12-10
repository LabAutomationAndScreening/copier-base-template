import re
import shutil
import subprocess
from pathlib import Path

import yaml

from .helpers import PROJECT_ROOT
from .helpers import SCRIPT_PATH_ROOT
from .helpers import run_copier_task

_EXIT_CODE_INVALID_REGEX = 2
_SCRIPT_PATH = SCRIPT_PATH_ROOT / "remove_precommit_hooks.py"


class TestRemovePrecommitHooksViaSubprocess:
    def _run_script(self, *, hook_id_regex: str, target_file: Path) -> subprocess.CompletedProcess[str]:
        return run_copier_task(_SCRIPT_PATH, "--hook-id-regex", hook_id_regex, "--target-file", str(target_file))

    def test_When_run_with_matching_hook__Then_hook_removed(self, tmp_path: Path) -> None:
        source_config = PROJECT_ROOT / ".pre-commit-config.yaml"
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = shutil.copyfile(source_config, config_path)
        original = config_path.read_text(encoding="utf-8")
        assert "id: check-json5" in original
        assert "id: trailing-whitespace" in original

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+check-json5\s*$", target_file=config_path)

        assert result.returncode == 0
        assert "Removed 1 matching hook" in result.stdout

        updated = config_path.read_text(encoding="utf-8")
        assert "id: check-json5" not in updated
        assert "id: trailing-whitespace" in updated

    def test_When_run_with_no_matching_hook__Then_file_unchanged(self, tmp_path: Path) -> None:
        source_config = PROJECT_ROOT / ".pre-commit-config.yaml"
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = shutil.copyfile(source_config, config_path)
        original = config_path.read_text(encoding="utf-8")

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+nonexistent-hook-xyz\s*$", target_file=config_path)

        assert result.returncode == 0
        assert "No matching hooks found" in result.stdout
        assert config_path.read_text(encoding="utf-8") == original

    def test_When_target_file_does_not_exist__Then_exits_with_error(self, tmp_path: Path) -> None:
        nonexistent_path = tmp_path / "does-not-exist.yaml"

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+some-hook\s*$", target_file=nonexistent_path)

        assert result.returncode != 0

    def test_When_invalid_regex_provided__Then_exits_with_code_2(self, tmp_path: Path) -> None:
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = config_path.write_text("repos: []\n", encoding="utf-8")

        result = self._run_script(hook_id_regex="[invalid-regex", target_file=config_path)

        assert result.returncode == _EXIT_CODE_INVALID_REGEX
        assert "Invalid regex pattern" in result.stdout

    def test_When_multiple_hooks_match__Then_all_removed_and_count_reported(self, tmp_path: Path) -> None:
        source_config = PROJECT_ROOT / ".pre-commit-config.yaml"
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = shutil.copyfile(source_config, config_path)

        hook_id_regex = r"^\s*-\s+id:\s+check-"
        original = config_path.read_text(encoding="utf-8")
        expected_removed = len([line for line in original.splitlines() if re.match(hook_id_regex, line) is not None])
        assert expected_removed > 1

        result = self._run_script(hook_id_regex=hook_id_regex, target_file=config_path)

        assert result.returncode == 0
        assert f"Removed {expected_removed} matching hook(s)" in result.stdout

        updated = config_path.read_text(encoding="utf-8")
        assert "id: check-" not in updated
        assert "id: trailing-whitespace" in updated

    def test_When_every_hook_of_a_repo_matches__Then_the_repo_entry_is_removed_with_them(self, tmp_path: Path) -> None:
        source_config = PROJECT_ROOT / ".pre-commit-config.yaml"
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = shutil.copyfile(source_config, config_path)
        original = config_path.read_text(encoding="utf-8")
        assert "repo: https://github.com/gruntwork-io/pre-commit" in original

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+helmlint\s*$", target_file=config_path)

        updated = config_path.read_text(encoding="utf-8")

        assert result.returncode == 0
        assert "repo: https://github.com/gruntwork-io/pre-commit" not in updated

    def test_Given_a_hook_holding_a_more_indented_id_line__When_that_hook_is_removed__Then_the_nested_lines_go_with_it(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = config_path.write_text(
            """repos:
  - repo: local
    hooks:
      - id: hook-to-remove
        entries:
          - id: nested-entry
            value: 1
      - id: hook-to-keep
        entry: "true"
""",
            encoding="utf-8",
        )

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+hook-to-remove\s*$", target_file=config_path)

        updated = config_path.read_text(encoding="utf-8")

        assert result.returncode == 0
        assert "id: hook-to-keep" in updated
        assert "id: hook-to-remove" not in updated
        assert "id: nested-entry" not in updated

    def test_Given_a_repo_whose_hook_lists_name_before_id__When_another_repos_hook_is_removed__Then_that_repo_is_kept(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = config_path.write_text(
            """repos:
  - repo: local
    hooks:
      - name: hook listing name first
        id: name-first-hook
        entry: "true"
        language: system

  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v6.0.0
    hooks:
      - id: trailing-whitespace
""",
            encoding="utf-8",
        )

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+trailing-whitespace\s*$", target_file=config_path)

        updated = config_path.read_text(encoding="utf-8")

        assert result.returncode == 0
        assert "id: trailing-whitespace" not in updated
        assert "id: name-first-hook" in updated

    def test_Given_a_comment_at_the_repo_indentation_before_its_hooks__When_one_of_its_hooks_is_removed__Then_the_repo_keeps_its_other_hook(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = config_path.write_text(
            """repos:
  - repo: https://github.com/pre-commit/pre-commit-hooks
  # a comment at the repo's own indentation, before its body
    rev: v6.0.0
    hooks:
      - id: trailing-whitespace
      - id: end-of-file-fixer
""",
            encoding="utf-8",
        )

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+trailing-whitespace\s*$", target_file=config_path)

        updated = yaml.safe_load(config_path.read_text(encoding="utf-8"))

        assert result.returncode == 0
        assert updated["repos"] == [
            {
                "repo": "https://github.com/pre-commit/pre-commit-hooks",
                "rev": "v6.0.0",
                "hooks": [{"id": "end-of-file-fixer"}],
            }
        ]

    def test_Given_a_comment_introducing_the_next_repo__When_every_hook_of_the_repo_before_it_is_removed__Then_the_comment_stays(
        self, tmp_path: Path
    ) -> None:
        next_repo_comment = "  # introduces the repo after the one being removed"
        config_path = tmp_path / ".pre-commit-config.yaml"
        _ = config_path.write_text(
            f"""repos:
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v6.0.0
    hooks:
      - id: trailing-whitespace

{next_repo_comment}
  - repo: local
    hooks:
      - id: kept-hook
        name: kept hook
        entry: "true"
        language: system
""",
            encoding="utf-8",
        )

        result = self._run_script(hook_id_regex=r"^\s*-\s+id:\s+trailing-whitespace\s*$", target_file=config_path)

        updated = config_path.read_text(encoding="utf-8")

        assert result.returncode == 0
        assert "repo: https://github.com/pre-commit/pre-commit-hooks" not in updated
        assert next_repo_comment in updated.splitlines()
