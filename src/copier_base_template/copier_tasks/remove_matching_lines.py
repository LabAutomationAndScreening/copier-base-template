import argparse
import re
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Remove every line of a file that matches a regex.")
    _ = parser.add_argument("--target-file", required=True)
    _ = parser.add_argument(
        "--line-regex",
        required=True,
        help=(
            "Searched within each line, including its line ending. Matching no line leaves the file as it is and succeeds:"
            " on a copier update, a line this task removed before is usually already gone."
        ),
    )
    _ = parser.add_argument(
        "--missing-file-ok",
        action="store_true",
        help="Succeed without changing anything when the target file doesn't exist.",
    )
    args = parser.parse_args()
    target_file = Path(args.target_file)
    if not target_file.exists():
        if not args.missing_file_ok:
            parser.error(f"{target_file} not found; pass --missing-file-ok if it may legitimately be absent")
        print(f"{target_file} not found; nothing to remove.")  # noqa: T201 # copier task output must reach the user
        return
    line_pattern = re.compile(args.line_regex)
    lines = target_file.read_text(encoding="utf-8").splitlines(keepends=True)
    _ = target_file.write_text("".join(line for line in lines if line_pattern.search(line) is None), encoding="utf-8")


if __name__ == "__main__":
    main()
