import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from .helpers import PROJECT_ROOT

_HOOK_SCRIPT = PROJECT_ROOT / ".config" / "hooks" / "check_test_class_member_order.py"


def _random_identifier() -> str:
    return f"x{uuid4().hex[:12]}"


def _write_test_file(*, directory: Path, source: str) -> Path:
    test_file = directory / f"test_{_random_identifier()}.py"
    _ = test_file.write_text(source, encoding="utf-8")
    return test_file


def _line_number(*, source: str, line: str) -> int:
    return source.splitlines().index(line) + 1


def _run_hook(*, paths: list[Path]) -> subprocess.CompletedProcess[str]:
    """Run the hook script the way pre-commit does, with the staged test files as arguments."""
    return subprocess.run(  # noqa: S603 # our own hook script
        [sys.executable, str(_HOOK_SCRIPT), *(str(path) for path in paths)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_When_a_helper_method_follows_a_test_case__Then_the_hook_fails_naming_the_helper_s_location(tmp_path: Path):
    test_class = f"Test{_random_identifier()}"
    helper = f"_{_random_identifier()}"
    source = f"""class {test_class}:
    def test_{_random_identifier()}(self):
        pass

    def {helper}(self):
        pass
"""
    test_file = _write_test_file(directory=tmp_path, source=source)

    result = _run_hook(paths=[test_file])

    helper_line = _line_number(source=source, line=f"    def {helper}(self):")

    assert result.returncode != 0
    assert f"{test_file}:{helper_line}: {test_class}.{helper}" in result.stderr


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


def test_When_a_file_has_imports_and_functions_outside_its_test_classes__Then_the_hook_passes(tmp_path: Path):
    test_file = _write_test_file(
        directory=tmp_path,
        source=f"""import uuid


def test_{_random_identifier()}():
    pass


def _{_random_identifier()}():
    return uuid.uuid4()
""",
    )

    result = _run_hook(paths=[test_file])

    assert result.returncode == 0, result.stderr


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
