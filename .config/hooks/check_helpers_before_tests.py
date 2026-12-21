# /// script
# requires-python = ">=3.12"
# ///
import ast
import io
import re
import sys
import tokenize
from pathlib import Path

# a reason must follow as its own comment, of at least two words separated by a space or tab, since a single word
# explains nothing
_SUPPRESSION = re.compile(r"# lint-ignore: helpers-before-tests # (?=[^\n]*\w[^\w\n \t]*[ \t][^\w\n]*\w)\S")
_HOW_TO_FIX = (
    "Move each member listed above the first test case it follows; when it serves only some tests, group it with "
    "them in a `Test...` class, or move them to a file of their own, rather than moving it far from its users. To "
    "keep one where it is, add `# lint-ignore: helpers-before-tests # <reason>` at the end of the line reported for it."
)


def _is_fixture(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in function.decorator_list:
        decorating_function = decorator
        if isinstance(decorator, ast.Call):
            decorating_function = decorator.func
        if isinstance(decorating_function, ast.Name):
            if decorating_function.id == "fixture":
                return True
            continue
        if isinstance(decorating_function, ast.Attribute):
            if decorating_function.attr == "fixture":
                return True
    return False


def _test_case_name(member: ast.stmt) -> str | None:
    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
        # pytest never collects a fixture as a test, whatever its name, so one named test_* is a helper
        if _is_fixture(member):
            return None
        if member.name.startswith("test"):
            return member.name
        return None
    if isinstance(member, ast.ClassDef):
        if member.name.startswith("Test"):
            return member.name
        return None
    return None


def _helper_name(member: ast.stmt) -> str | None:
    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return member.name
    if isinstance(member, ast.Assign):
        return ast.unparse(member.targets[0])
    if isinstance(member, ast.AnnAssign):
        return ast.unparse(member.target)
    if isinstance(member, ast.TypeAlias):
        return ast.unparse(member.name)
    return None


def _comments_by_line(source: str) -> dict[int, str]:
    comments: dict[int, str] = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            comments[token.start[0]] = token.string
    return comments


def _is_suppressed(*, comments: dict[int, str], line: int) -> bool:
    if line not in comments:
        return False
    if _SUPPRESSION.search(comments[line]) is None:
        return False
    return True


def _misplaced_members_of_scope(*, path: str, comments: dict[int, str], body: list[ast.stmt], prefix: str) -> list[str]:
    problems: list[str] = []
    first_test_case: str | None = None
    # TODO: statements nested in if/try/with blocks aren't looked into, so a helper or test case defined inside one
    # goes unseen. No test file in this template chain does that today; if one starts to, treat those blocks'
    # statements as part of the enclosing scope.
    for member in body:
        test_case_name = _test_case_name(member)
        if test_case_name is not None:
            if first_test_case is None:
                first_test_case = test_case_name
            if isinstance(member, ast.ClassDef):
                problems.extend(
                    _misplaced_members_of_scope(
                        path=path, comments=comments, body=member.body, prefix=f"{prefix}{member.name}."
                    )
                )
            continue
        helper_name = _helper_name(member)
        if helper_name is None:
            continue
        if first_test_case is None:
            continue
        if _is_suppressed(comments=comments, line=member.lineno):
            continue
        problems.append(f"{path}:{member.lineno}: {prefix}{helper_name} follows {prefix}{first_test_case}")
    return problems


def _misplaced_members(*, path: str) -> list[str]:
    source = Path(path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    return _misplaced_members_of_scope(path=path, comments=_comments_by_line(source), body=tree.body, prefix="")


def main(*, paths: list[str]) -> int:
    problems: list[str] = []
    for path in paths:
        problems.extend(_misplaced_members(path=path))
    for problem in problems:
        print(problem, file=sys.stderr)  # noqa: T201 # a hook reports to the person or agent committing on stderr
    if problems:
        print(_HOW_TO_FIX, file=sys.stderr)  # noqa: T201 # a hook reports to the person or agent committing on stderr
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(paths=sys.argv[1:]))
