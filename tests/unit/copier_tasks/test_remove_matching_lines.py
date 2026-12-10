from pathlib import Path

import pytest
from faker import Faker

from .helpers import SCRIPT_PATH_ROOT
from .helpers import run_copier_task

_SCRIPT_PATH = SCRIPT_PATH_ROOT / "remove_matching_lines.py"


class TestRemoveMatchingLinesViaSubprocess:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.faker = faker
        self.target_file = tmp_path / f"{faker.word()}.ini"

    def test_When_several_lines_match__Then_every_matching_line_is_removed_and_the_rest_kept_in_order(self):
        marker = f"marker_{self.faker.uuid4().replace('-', '')}"
        kept = [self.faker.sentence() for _ in range(4)]
        _ = self.target_file.write_text(
            f"{kept[0]}\n{self.faker.sentence()} {marker}\n{kept[1]}\n{kept[2]}\n{marker} {self.faker.sentence()}\n{kept[3]}\n",
            encoding="utf-8",
        )

        result = run_copier_task(_SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", marker)

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_text(encoding="utf-8") == "".join(f"{line}\n" for line in kept)

    def test_When_no_line_matches__Then_it_succeeds_leaving_the_file_as_it_is(self):
        content = "".join(f"{self.faker.sentence()}\n" for _ in range(3))
        _ = self.target_file.write_text(content, encoding="utf-8")

        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", f"marker_{self.faker.uuid4()}"
        )

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_text(encoding="utf-8") == content

    def test_Given_lines_ending_in_crlf__When_no_line_matches__Then_the_file_bytes_are_unchanged(self):
        content = "".join(f"{self.faker.sentence()}\r\n" for _ in range(3)).encode()
        _ = self.target_file.write_bytes(content)

        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", f"marker_{self.faker.uuid4()}"
        )

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_bytes() == content

    def test_Given_lines_ending_in_crlf__When_one_line_matches__Then_the_other_lines_keep_their_crlf(self):
        marker = f"marker_{self.faker.uuid4().replace('-', '')}"
        kept = [self.faker.sentence() for _ in range(2)]
        _ = self.target_file.write_bytes(f"{kept[0]}\r\n{marker}\r\n{kept[1]}\r\n".encode())

        result = run_copier_task(_SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", marker)

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_bytes() == f"{kept[0]}\r\n{kept[1]}\r\n".encode()

    def test_Given_a_read_only_file__When_no_line_matches__Then_it_succeeds_without_writing_to_it(self):
        content = "".join(f"{self.faker.sentence()}\n" for _ in range(3))
        _ = self.target_file.write_text(content, encoding="utf-8")
        self.target_file.chmod(0o444)

        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", f"marker_{self.faker.uuid4()}"
        )

        assert result.returncode == 0, result.stderr
        assert self.target_file.read_text(encoding="utf-8") == content

    def test_Given_the_target_file_does_not_exist__When_run__Then_it_fails_naming_the_file(self):
        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", self.faker.word()
        )

        assert result.returncode != 0
        assert str(self.target_file) in result.stdout + result.stderr

    def test_Given_the_target_file_does_not_exist__When_run_with_missing_file_ok__Then_it_succeeds_naming_the_file_and_creates_nothing(
        self,
    ):
        result = run_copier_task(
            _SCRIPT_PATH, "--target-file", str(self.target_file), "--line-regex", self.faker.word(), "--missing-file-ok"
        )

        assert result.returncode == 0, result.stderr
        assert str(self.target_file) in result.stdout
        assert not self.target_file.exists()
