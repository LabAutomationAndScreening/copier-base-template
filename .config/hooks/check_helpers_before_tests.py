import ast
import re
import sys
from pathlib import Path

# a reason must follow as its own comment, holding at least one word
_SUPPRESSION = re.compile(r"# lint-ignore: helpers-before-tests # (?=\S).*\w")


def _misplaced_members_of_scope(*, path: str, lines: list[str], body: list[ast.stmt], prefix: str) -> list[str]:
    problems: list[str] = []
    seen_test_case = False
    for member in body:
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if member.name.startswith("test"):
                seen_test_case = True
                continue
            member_name = member.name
        elif isinstance(member, ast.Assign):
            member_name = ast.unparse(member.targets[0])
        elif isinstance(member, ast.AnnAssign):
            member_name = ast.unparse(member.target)
        elif isinstance(member, ast.ClassDef):
            if member.name.startswith("Test"):
                seen_test_case = True
                continue
            member_name = member.name
        else:
            continue
        if not seen_test_case:
            continue
        if _SUPPRESSION.search(lines[member.lineno - 1]) is not None:
            continue
        problems.append(f"{path}:{member.lineno}: {prefix}{member_name}")
    return problems


def _misplaced_members(*, path: str) -> list[str]:
    source = Path(path).read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source)
    problems = _misplaced_members_of_scope(path=path, lines=lines, body=tree.body, prefix="")
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef):
            continue
        if not cls.name.startswith("Test"):
            continue
        problems.extend(_misplaced_members_of_scope(path=path, lines=lines, body=cls.body, prefix=f"{cls.name}."))
    return problems


def main(*, paths: list[str]) -> int:
    problems: list[str] = []
    for path in paths:
        problems.extend(_misplaced_members(path=path))
    for problem in problems:
        print(problem, file=sys.stderr)  # noqa: T201 # a hook reports to the person or agent committing on stderr
    if problems:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(paths=sys.argv[1:]))
