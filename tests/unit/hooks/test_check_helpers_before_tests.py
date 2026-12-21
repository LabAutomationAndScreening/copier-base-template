import random
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from .helpers import PROJECT_ROOT

_HOOK_SCRIPT = PROJECT_ROOT / ".config" / "hooks" / "check_helpers_before_tests.py"
_FIXTURE_DECORATORS = {
    "attribute-of-pytest": "@pytest.fixture",
    "called-with-arguments": "@pytest.fixture(autouse=True)",
    "imported-by-name": "@fixture",
    "another-plugin-s-fixture": "@pytest_asyncio.fixture",
}


def _random_identifier() -> str:
    return f"x{uuid4().hex[:12]}"


def _random_reason() -> str:
    return f"{_random_identifier()} {_random_identifier()}"


def _write_test_file(*, directory: Path, source: str) -> Path:
    test_file = directory / f"test_{_random_identifier()}.py"
    _ = test_file.write_text(source, encoding="utf-8")
    return test_file


def _line_number(*, source: str, line: str) -> int:
    return source.splitlines().index(line) + 1


def _run_hook(*, paths: list[Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 # our own hook script
        [sys.executable, str(_HOOK_SCRIPT), *(str(path) for path in paths)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _hooks_running_the_script() -> list[dict[str, object]]:
    config = yaml.safe_load((PROJECT_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    script = str(_HOOK_SCRIPT.relative_to(PROJECT_ROOT))
    return [hook for repo in config["repos"] for hook in repo["hooks"] if script in hook.get("entry", "")]


def test_When_a_helper_method_follows_a_test_case__Then_the_hook_fails_naming_the_helper_s_location_and_the_test_case_it_follows(
    tmp_path: Path,
):
    test_class = f"Test{_random_identifier()}"
    test_case = f"test_{_random_identifier()}"
    helper = f"_{_random_identifier()}"
    source = f"""class {test_class}:
    def {test_case}(self):
        pass

    def {helper}(self):
        pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"    def {helper}(self):")
    helper_report = [line for line in result.stderr.splitlines() if line.startswith(f"{test_file}:{helper_line}: ")]

    assert result.returncode != 0
    assert len(helper_report) == 1, result.stderr
    assert helper_report[0].startswith(f"{test_file}:{helper_line}: {test_class}.{helper}")
    assert test_case in helper_report[0]


def test_When_a_helper_method_precedes_every_test_case__Then_the_hook_passes(tmp_path: Path):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f"""class Test{_random_identifier()}:
    def _{_random_identifier()}(self):
        pass

    def test_{_random_identifier()}(self):
        pass
""",
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


def test_When_a_class_pytest_does_not_collect_has_a_method_after_a_test_named_one__Then_the_hook_passes(tmp_path: Path):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f"""class Fake{_random_identifier()}:
    def test_{_random_identifier()}(self):
        pass

    def _{_random_identifier()}(self):
        pass
""",
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


def test_When_a_file_s_imports_and_helper_functions_precede_its_test_functions__Then_the_hook_passes(tmp_path: Path):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f"""import uuid


def _{_random_identifier()}():
    return uuid.uuid4()


def test_{_random_identifier()}():
    pass
""",
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


def test_When_a_helper_function_follows_a_test_function_outside_any_class__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path,
):
    helper = f"_{_random_identifier()}"
    source = f"""def test_{_random_identifier()}():
    pass


def {helper}():
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"def {helper}():")

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


def test_When_a_test_class_opens_with_a_docstring__Then_the_hook_passes(tmp_path: Path):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f'''class Test{_random_identifier()}:
    """{_random_identifier()}"""

    def test_{_random_identifier()}(self):
        pass
''',
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


def test_When_a_class_attribute_follows_a_test_case__Then_the_hook_fails_naming_the_attribute_s_location(
    tmp_path: Path,
):
    test_class = f"Test{_random_identifier()}"
    attribute = _random_identifier()
    source = f"""class {test_class}:
    def test_{_random_identifier()}(self):
        pass

    {attribute} = None
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    attribute_line = _line_number(source=source, line=f"    {attribute} = None")

    assert result.returncode != 0
    assert f"{test_file}:{attribute_line}: {test_class}.{attribute}" in result.stderr


def test_When_a_helper_function_follows_a_test_class__Then_the_hook_fails_naming_the_helper_s_location(tmp_path: Path):
    helper = f"_{_random_identifier()}"
    source = f"""class Test{_random_identifier()}:
    def test_{_random_identifier()}(self):
        pass


def {helper}():
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"def {helper}():")

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


def test_When_a_class_pytest_does_not_collect_follows_a_test_function__Then_the_hook_fails_naming_the_class_s_location(
    tmp_path: Path,
):
    helper_class = f"Fake{_random_identifier()}"
    source = f"""def test_{_random_identifier()}():
    pass


class {helper_class}:
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_class_line = _line_number(source=source, line=f"class {helper_class}:")

    assert result.returncode != 0
    assert f"{test_file}:{helper_class_line}: {helper_class}" in result.stderr


def test_When_a_helper_following_a_test_case_carries_a_suppression_with_a_reason__Then_the_hook_passes(tmp_path: Path):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f"""def test_{_random_identifier()}():
    pass


def _{_random_identifier()}():  # lint-ignore: helpers-before-tests # {_random_reason()}
    pass
""",
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


def test_When_a_helper_following_a_test_case_carries_a_suppression_without_a_reason__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path,
):
    helper = f"_{_random_identifier()}"
    helper_definition = f"def {helper}():  # lint-ignore: helpers-before-tests"
    source = f"""def test_{_random_identifier()}():
    pass


{helper_definition}
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=helper_definition)

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


def test_When_a_helper_following_a_test_case_carries_a_suppression_whose_reason_has_no_word__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path,
):
    helper = f"_{_random_identifier()}"
    helper_definition = f"def {helper}():  # lint-ignore: helpers-before-tests # -"
    source = f"""def test_{_random_identifier()}():
    pass


{helper_definition}
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=helper_definition)

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


@pytest.mark.parametrize(
    "reason",
    [
        pytest.param("{word}", id="a-plain-word"),
        pytest.param("{word}'s", id="a-word-holding-an-apostrophe"),
        pytest.param("{word}-{other_word}", id="a-hyphenated-word"),
    ],
)
def test_When_a_helper_following_a_test_case_carries_a_suppression_whose_reason_is_one_word__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path, reason: str
):
    helper = f"_{_random_identifier()}"
    one_word = reason.format(word=_random_identifier(), other_word=_random_identifier())
    helper_definition = f"def {helper}():  # lint-ignore: helpers-before-tests # {one_word}"
    source = f"""def test_{_random_identifier()}():
    pass


{helper_definition}
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=helper_definition)

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


def test_When_a_helper_following_a_test_case_holds_the_suppression_text_in_a_string__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path,
):
    helper = f"_{_random_identifier()}"
    assignment = f'{helper} = "# lint-ignore: helpers-before-tests # {_random_identifier()}"'
    source = f"""def test_{_random_identifier()}():
    pass


{assignment}
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=assignment)

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


def test_When_a_type_alias_follows_a_test_case__Then_the_hook_fails_naming_the_alias_s_location(tmp_path: Path):
    alias = f"_{_random_identifier()}"
    statement = f"type {alias} = int"
    source = f"""def test_{_random_identifier()}():
    pass


{statement}
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    alias_line = _line_number(source=source, line=statement)

    assert result.returncode != 0
    assert f"{test_file}:{alias_line}: {alias}" in result.stderr


@pytest.mark.parametrize("decorator", list(_FIXTURE_DECORATORS.values()), ids=list(_FIXTURE_DECORATORS.keys()))
def test_When_a_fixture_named_like_a_test_case_precedes_a_helper_and_the_first_test_case__Then_the_hook_passes(
    tmp_path: Path, decorator: str
):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f"""{decorator}
def test_{_random_identifier()}():
    pass


def _{_random_identifier()}():
    pass


def test_{_random_identifier()}():
    pass
""",
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


def test_When_a_fixture_named_like_a_test_case_follows_a_test_case__Then_the_hook_fails_naming_the_fixture_s_location(
    tmp_path: Path,
):
    fixture = f"test_{_random_identifier()}"
    source = f"""def test_{_random_identifier()}():
    pass


{random.choice(list(_FIXTURE_DECORATORS.values()))}
def {fixture}():
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    fixture_line = _line_number(source=source, line=f"def {fixture}():")

    assert result.returncode != 0
    assert f"{test_file}:{fixture_line}: {fixture}" in result.stderr


@pytest.mark.parametrize(
    "decorator",
    [
        pytest.param(f"@pytest.mark.{_random_identifier()}", id="attribute-not-named-fixture"),
        pytest.param(f"@{_random_identifier()}", id="bare-name-not-fixture"),
    ],
)
def test_When_a_helper_follows_a_test_case_with_a_decorator_other_than_a_fixture_s__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path, decorator: str
):
    helper = f"_{_random_identifier()}"
    source = f"""{decorator}
def test_{_random_identifier()}():
    pass


def {helper}():
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"def {helper}():")

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


def test_When_an_annotated_assignment_follows_a_test_case__Then_the_hook_fails_naming_the_assignment_s_location(
    tmp_path: Path,
):
    name = f"_{_random_identifier()}"
    assignment = f"{name}: int = 0"
    source = f"""def test_{_random_identifier()}():
    pass


{assignment}
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    assignment_line = _line_number(source=source, line=assignment)

    assert result.returncode != 0
    assert f"{test_file}:{assignment_line}: {name}" in result.stderr


def test_When_an_async_helper_function_follows_a_test_case__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path,
):
    helper = f"_{_random_identifier()}"
    source = f"""def test_{_random_identifier()}():
    pass


async def {helper}():
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"async def {helper}():")

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {helper}" in result.stderr


def test_When_a_helper_method_follows_a_test_case_in_a_nested_test_class__Then_the_hook_fails_naming_the_helper_s_location(
    tmp_path: Path,
):
    outer_class = f"Test{_random_identifier()}"
    inner_class = f"Test{_random_identifier()}"
    helper = f"_{_random_identifier()}"
    source = f"""class {outer_class}:
    class {inner_class}:
        def test_{_random_identifier()}(self):
            pass

        def {helper}(self):
            pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"        def {helper}(self):")

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {outer_class}.{inner_class}.{helper}" in result.stderr


def test_When_a_helper_function_follows_several_test_cases__Then_the_hook_names_the_first_of_them(tmp_path: Path):
    first_test_case = f"test_{_random_identifier()}"
    later_test_case = f"test_{_random_identifier()}"
    helper = f"_{_random_identifier()}"
    source = f"""def {first_test_case}():
    pass


def {later_test_case}():
    pass


def {helper}():
    pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"def {helper}():")
    helper_report = [line for line in result.stderr.splitlines() if line.startswith(f"{test_file}:{helper_line}: ")]

    assert len(helper_report) == 1, result.stderr
    assert first_test_case in helper_report[0]
    assert later_test_case not in helper_report[0]


def test_When_a_decorated_helper_following_a_test_case_carries_a_suppression_on_its_def_line__Then_the_hook_passes(
    tmp_path: Path,
):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f"""import pytest


def test_{_random_identifier()}():
    pass


@pytest.fixture
def _{_random_identifier()}():  # lint-ignore: helpers-before-tests # {_random_reason()}
    pass
""",
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


def test_When_pre_commit_picks_the_files_the_hook_checks__Then_it_picks_test_modules_and_nothing_else():
    test_module_names = [
        f"test_{_random_identifier()}.py",
        f"tests/unit/{_random_identifier()}/test_{_random_identifier()}.py",
    ]
    other_names = [
        f"tests/unit/{_random_identifier()}.py",
        "tests/unit/conftest.py",
        f"tests/unit/test_{_random_identifier()}.py.jinja",
    ]

    hooks = _hooks_running_the_script()

    assert len(hooks) == 1
    files = hooks[0]["files"]
    assert isinstance(files, str)
    assert [name for name in test_module_names if re.search(files, name) is None] == []
    assert [name for name in other_names if re.search(files, name) is not None] == []
