import re

import pytest
from faker import Faker

from .helpers import pre_commit_hook


@pytest.mark.parametrize(
    "hook_id",
    [
        pytest.param("trailing-whitespace", id="trailing-whitespace"),
        pytest.param("end-of-file-fixer", id="end-of-file-fixer"),
    ],
)
def test_When_pre_commit_selects_files_for_a_whitespace_fixer__Then_a_snapshot_folder_directly_under_tests_is_excluded(
    hook_id: str, faker: Faker
):
    path = f"{faker.word()}/tests/__{faker.word()}_snapshots__/{faker.file_name()}"

    exclude = pre_commit_hook(hook_id=hook_id)["exclude"]
    assert isinstance(exclude, str)

    excluded = re.search(exclude, path) is not None

    assert excluded
