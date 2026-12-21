import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

# Stands in for the GitHub CLI: records each call's arguments, then answers with the response the test registered for
# exactly those arguments, or fails as gh does for anything unregistered. Arguments registered with several responses
# get them one per call, the last one again from then on. A GraphQL call is looked up by the connection its query asks
# a pull request for, since the query's whole text is the caller's own business.
_FAKE_GH = """#!{python}
import json, os, pathlib, sys
state = pathlib.Path(os.environ["FAKE_GH_DIR"])
args = sys.argv[1:]
with (state / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(args) + "\\n")
has_token = "GH_TOKEN" in os.environ or "GITHUB_TOKEN" in os.environ
works_with = (state / "works-with").read_text()
if works_with == "stored-login" and has_token:
    sys.stderr.write("gh: Resource not accessible by integration (HTTP 403)\\n")
    sys.exit(1)
if works_with == "token" and not has_token:
    sys.stderr.write("To get started with GitHub CLI, please run:  gh auth login\\n")
    sys.exit(4)
if (state / "refuse-gh-repo").exists() and "GH_REPO" in os.environ:
    sys.stderr.write("fake gh: GH_REPO is set, so gh would take the repo from it rather than the checkout\\n")
    sys.exit(1)
responses = json.loads((state / "responses.json").read_text())
key = json.dumps(args)
if args[:2] == ["api", "graphql"]:
    key = next((k for k in responses if k.startswith("graphql:") and k.removeprefix("graphql:") + "(" in key), key)
in_turn = responses.get(key)
if in_turn is None:
    sys.stderr.write("fake gh: no response registered for " + " ".join(args) + "\\n")
    sys.exit(1)
response = in_turn[0]
if len(in_turn) > 1:
    responses[key] = in_turn[1:]
    (state / "responses.json").write_text(json.dumps(responses))
sys.stdout.write(response["stdout"])
sys.stderr.write(response["stderr"])
sys.exit(response["exit_code"])
"""


@dataclass(frozen=True)
class FakeGh:
    path: str
    state_dir: Path

    def respond(self, *, args: list[str], stdout: str = "", stderr: str = "", exit_code: int = 0) -> None:
        self._register(key=json.dumps(args), in_turn=[{"stdout": stdout, "stderr": stderr, "exit_code": exit_code}])

    def respond_in_turn(self, *, args: list[str], stdouts: list[str]) -> None:
        """Answer each call with these arguments with the next of `stdouts`, and with the last one once they run out."""
        self._register(
            key=json.dumps(args), in_turn=[{"stdout": stdout, "stderr": "", "exit_code": 0} for stdout in stdouts]
        )

    def work_only_with_stored_login(self) -> None:
        """Refuse every call made with a token in the environment, as GitHub does for a token that can't reach the repo."""
        _ = (self.state_dir / "works-with").write_text("stored-login", encoding="utf-8")

    def work_only_with_token(self) -> None:
        """Fail every call made without a token in the environment, as gh does when nobody is logged in."""
        _ = (self.state_dir / "works-with").write_text("token", encoding="utf-8")

    def refuse_gh_repo(self) -> None:
        """Fail every call made with GH_REPO in the environment, which gh obeys over the checkout's remote."""
        _ = (self.state_dir / "refuse-gh-repo").write_text("", encoding="utf-8")

    def fail_before_responding(self, *, args: list[str], stderr: str, failures_before_each: list[int]) -> None:
        """Put failed calls in front of the answers already registered for these arguments.

        The n-th of `failures_before_each` is how many calls fail before the n-th answer; with more of those than
        answers, the last answer is given again.
        """
        answers = self._registered(key=json.dumps(args))
        failure: dict[str, str | int] = {"stdout": "", "stderr": stderr, "exit_code": 1}
        in_turn: list[dict[str, str | int]] = []
        for index, failures in enumerate(failures_before_each):
            in_turn += [failure] * failures
            in_turn.append(answers[min(index, len(answers) - 1)])
        self._register(key=json.dumps(args), in_turn=in_turn)

    def respond_graphql(self, *, connection: str, stdout: str) -> None:
        """Answer every GraphQL query that asks for `connection`, such as a pull request's `reviewThreads`."""
        self._register(key=f"graphql:{connection}", in_turn=[{"stdout": stdout, "stderr": "", "exit_code": 0}])

    def _registered(self, *, key: str) -> list[dict[str, str | int]]:
        responses: dict[str, list[dict[str, str | int]]] = json.loads(
            (self.state_dir / "responses.json").read_text(encoding="utf-8")
        )
        return responses[key]

    def _register(self, *, key: str, in_turn: list[dict[str, str | int]]) -> None:
        responses_file = self.state_dir / "responses.json"
        responses = json.loads(responses_file.read_text(encoding="utf-8"))
        responses[key] = in_turn
        _ = responses_file.write_text(json.dumps(responses), encoding="utf-8")

    def calls(self) -> list[list[str]]:
        calls_file = self.state_dir / "calls.jsonl"
        if not calls_file.exists():
            return []
        return [json.loads(line) for line in calls_file.read_text(encoding="utf-8").splitlines()]


def make_fake_gh(*, root: Path) -> FakeGh:
    bin_dir = root / "fake-bin"
    state_dir = root / "fake-gh"
    bin_dir.mkdir()
    state_dir.mkdir()
    gh = bin_dir / "gh"
    _ = gh.write_text(_FAKE_GH.format(python=sys.executable), encoding="utf-8")
    gh.chmod(0o755)
    _ = (state_dir / "responses.json").write_text("{}", encoding="utf-8")
    _ = (state_dir / "works-with").write_text("either", encoding="utf-8")
    return FakeGh(path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", state_dir=state_dir)


def make_missing_gh(*, root: Path) -> FakeGh:
    """Return a FakeGh whose PATH holds only git, so the code under test finds no `gh` at all."""
    bin_dir = root / "git-only-bin"
    state_dir = root / "fake-gh"
    bin_dir.mkdir()
    state_dir.mkdir()
    git_path = shutil.which("git")
    assert git_path is not None
    (bin_dir / "git").symlink_to(git_path)
    return FakeGh(path=str(bin_dir), state_dir=state_dir)
