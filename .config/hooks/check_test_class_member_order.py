import ast
import sys
from pathlib import Path


def _misplaced_members(*, path: str) -> list[str]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    problems: list[str] = []
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef):
            continue
        if not cls.name.startswith("Test"):
            continue
        seen_test_case = False
        for member in cls.body:
            if isinstance(member, ast.FunctionDef):
                if member.name.startswith("test"):
                    seen_test_case = True
                    continue
                member_name = member.name
            elif isinstance(member, ast.Assign):
                member_name = ast.unparse(member.targets[0])
            else:
                continue
            if not seen_test_case:
                continue
            problems.append(f"{path}:{member.lineno}: {cls.name}.{member_name}")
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
