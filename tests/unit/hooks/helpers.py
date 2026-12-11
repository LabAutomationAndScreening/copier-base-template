import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
HOOK_SCRIPT = PROJECT_ROOT / ".config" / "hooks" / "check_pr_branch_up_to_date.py"


def pre_commit_hook(*, hook_id: str) -> dict[str, object]:
    config = yaml.safe_load((PROJECT_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = [hook for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == hook_id]
    assert len(hooks) == 1
    hook = hooks[0]
    assert isinstance(hook, dict)
    return hook


REMOTE_NAME = "origin"
GITHUB_HOST = "github.com"
WITHOUT_DOT_GIT = "-without-dot-git"

# a global or system git config (a hooks path, commit signing, a default branch) would change what these repos do
_GIT_ENV = os.environ | {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}

# Stands in for the GitHub CLI: records each call's arguments, then answers with the response the test registered for
# exactly those arguments, or fails as gh does for anything unregistered.
_FAKE_GH = """#!{python}
import json, os, pathlib, sys
state = pathlib.Path(os.environ["FAKE_GH_DIR"])
with (state / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
responses = json.loads((state / "responses.json").read_text())
response = responses.get(json.dumps(sys.argv[1:]))
if response is None:
    sys.stderr.write("fake gh: no response registered for " + " ".join(sys.argv[1:]) + "\\n")
    sys.exit(1)
sys.stdout.write(response["stdout"])
sys.stderr.write(response["stderr"])
sys.exit(response["exit_code"])
"""


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(  # noqa: S603 # git with the test's own arguments
        ["git", *args],  # noqa: S607 # whichever git is on PATH, as the hook itself runs
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=_GIT_ENV,
    ).stdout.strip()


def commit(*, repo: Path, message: str) -> str:
    _ = git("commit", "--allow-empty", "-m", message, cwd=repo)
    return git("rev-parse", "HEAD", cwd=repo)


@dataclass(frozen=True)
class GitHubRepo:
    owner: str
    name: str
    # which of git's URL forms the push remote uses for this repo: "https", "scp-style-ssh", "ssh-url",
    # "ssh-over-https-port" (GitHub's SSH host on port 443, for networks that block port 22), or, for a remote the hook
    # doesn't take for GitHub, "local-path" or "http"; with a "-without-dot-git" suffix, the URL leaves off the ".git"
    # GitHub doesn't require, as a GitHub Codespace's clone does
    url_form: str = "https"
    # "user:token" or "token" written into an http(s) URL, as a CI job's remote often carries it
    credentials: str | None = None

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def url(self) -> str:
        if self.url_form.endswith(WITHOUT_DOT_GIT):
            with_dot_git = replace(self, url_form=self.url_form.removesuffix(WITHOUT_DOT_GIT)).url
            return with_dot_git.removesuffix(".git")
        userinfo = "" if self.credentials is None else f"{self.credentials}@"
        return {
            "https": f"https://{userinfo}{GITHUB_HOST}/{self.slug}.git",
            "http": f"http://{userinfo}{GITHUB_HOST}/{self.slug}.git",
            "scp-style-ssh": f"git@{GITHUB_HOST}:{self.slug}.git",
            "ssh-url": f"ssh://git@{GITHUB_HOST}/{self.slug}.git",
            "ssh-over-https-port": f"ssh://git@ssh.{GITHUB_HOST}:443/{self.slug}.git",
            "local-path": f"/srv/git/{self.slug}.git",
        }[self.url_form]

    @property
    def url_without_credentials(self) -> str:
        return replace(self, credentials=None).url


@dataclass(frozen=True)
class Repos:
    """Local stand-ins for a pull request's repos, and the clone that pushes its branch.

    `upstream` holds the base branch and `pushed_to` the pull request's branch: the same bare repo, unless the branch
    is pushed to a fork. `work` is a clone of `pushed_to`, and `other` a clone of `upstream` that moves the base on
    without `work` fetching it.
    """

    upstream: Path
    pushed_to: Path
    work: Path
    other: Path
    base: str
    branch: str


def make_repos(*, root: Path, base: str, branch: str, fork: bool = False) -> Repos:
    """Push `base` with one commit to `upstream`, then `branch` with one commit on top of it to `pushed_to`."""
    upstream = root / "upstream.git"
    seed = root / "seed"
    _ = git("init", "--bare", "--initial-branch", base, str(upstream), cwd=root)
    _ = git("clone", str(upstream), str(seed), cwd=root)
    _ = git("switch", "--create", base, cwd=seed)
    _ = commit(repo=seed, message="base")
    _ = git("push", REMOTE_NAME, base, cwd=seed)
    pushed_to = upstream
    if fork:
        pushed_to = root / "fork.git"
        _ = git("clone", "--bare", str(upstream), str(pushed_to), cwd=root)
    work = root / "work"
    _ = git("clone", "--branch", base, str(pushed_to), str(work), cwd=root)
    _ = git("switch", "--create", branch, cwd=work)
    _ = commit(repo=work, message="branch")
    _ = git("push", REMOTE_NAME, branch, cwd=work)
    other = root / "other"
    _ = git("clone", "--branch", base, str(upstream), str(other), cwd=root)
    return Repos(upstream=upstream, pushed_to=pushed_to, work=work, other=other, base=base, branch=branch)


def move_base_on(repos: Repos) -> str:
    """Push a new commit to the base in `upstream` from `other`, leaving `work` unaware of it until it fetches."""
    tip = commit(repo=repos.other, message="base moved on")
    _ = git("push", REMOTE_NAME, repos.base, cwd=repos.other)
    return tip


@dataclass(frozen=True)
class FakeGh:
    path: str
    state_dir: Path

    def respond(self, *, args: list[str], stdout: str = "", stderr: str = "", exit_code: int = 0) -> None:
        responses_file = self.state_dir / "responses.json"
        responses = json.loads(responses_file.read_text(encoding="utf-8"))
        responses[json.dumps(args)] = {"stdout": stdout, "stderr": stderr, "exit_code": exit_code}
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
    return FakeGh(path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", state_dir=state_dir)


def make_missing_gh(*, root: Path) -> FakeGh:
    """Return a FakeGh whose PATH holds only git, so the hook finds no `gh` at all."""
    bin_dir = root / "git-only-bin"
    state_dir = root / "fake-gh"
    bin_dir.mkdir()
    state_dir.mkdir()
    git_path = shutil.which("git")
    assert git_path is not None
    (bin_dir / "git").symlink_to(git_path)
    return FakeGh(path=str(bin_dir), state_dir=state_dir)


def run_hook(  # noqa: PLR0913 # one argument per value pre-commit hands a pre-push hook
    *,
    repos: Repos,
    fake_gh: FakeGh,
    pushed_to: GitHubRepo,
    commit_pushed: str | None,
    remote_ref: str,
    local_ref: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the hook script the way pre-commit's pre-push stage does: in the pushing clone, with its PRE_COMMIT_ vars.

    The remote URL names `pushed_to` on GitHub; `fake_gh` answers for GitHub, and git reads only the local clones,
    with that URL mapped to `repos.pushed_to` for any git command that reaches it.
    `local_ref` is the local ref being pushed, by default the one `remote_ref` names, as a plain `git push` has it.
    `extra_env` is anything else the pushing shell has set, such as a git tracing variable.
    """
    env = _GIT_ENV | {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{repos.pushed_to}.insteadOf",
        "GIT_CONFIG_VALUE_0": pushed_to.url,
        "PATH": fake_gh.path,
        "FAKE_GH_DIR": str(fake_gh.state_dir),
        "PRE_COMMIT_REMOTE_NAME": REMOTE_NAME,
        "PRE_COMMIT_REMOTE_URL": pushed_to.url,
        "PRE_COMMIT_REMOTE_BRANCH": remote_ref,
        "PRE_COMMIT_LOCAL_BRANCH": remote_ref if local_ref is None else local_ref,
    }
    if commit_pushed is not None:
        env["PRE_COMMIT_TO_REF"] = commit_pushed
    if extra_env is not None:
        env |= extra_env
    return subprocess.run(  # noqa: S603 # our own hook script
        [sys.executable, str(HOOK_SCRIPT)],
        cwd=repos.work,
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def pr_list_args(*, repo: GitHubRepo, head_owner: str, branch: str) -> list[str]:
    return [
        "api",
        "--hostname",
        GITHUB_HOST,
        "--method",
        "GET",
        f"repos/{repo.slug}/pulls",
        "-f",
        "state=open",
        "-f",
        f"head={head_owner}:{branch}",
        "--paginate",
        "--slurp",
    ]


def respond_pull_requests(
    *, fake_gh: FakeGh, repo: GitHubRepo, head_owner: str, branch: str, pages: list[list[dict[str, object]]]
) -> None:
    """Answer the open pull request lookup in `repo` for `head_owner:branch`, as `--paginate --slurp` does: a list of pages."""
    fake_gh.respond(args=pr_list_args(repo=repo, head_owner=head_owner, branch=branch), stdout=json.dumps(pages))


def pull_request_entry(*, number: int, url: str, base: str, head: GitHubRepo | None) -> dict[str, object]:
    """Return a pull request as GitHub's REST API lists it; a `head` of None is a pull request whose fork was deleted."""
    head_repo = None
    if head is not None:
        head_repo = {"full_name": head.slug}
    return {"number": number, "html_url": url, "base": {"ref": base}, "head": {"repo": head_repo}}


def base_tip_args(*, repo: GitHubRepo, base: str) -> list[str]:
    return [
        "api",
        "--hostname",
        GITHUB_HOST,
        f"repos/{repo.slug}/git/ref/heads/{quote(base, safe='/')}",
        "--jq",
        ".object.sha",
    ]


def respond_base_tip(*, fake_gh: FakeGh, repo: GitHubRepo, base: str, sha: str) -> None:
    fake_gh.respond(args=base_tip_args(repo=repo, base=base), stdout=f"{sha}\n")


def repo_view_args(repo: GitHubRepo) -> list[str]:
    return ["repo", "view", f"{GITHUB_HOST}/{repo.slug}", "--json", "owner,name,parent"]


def respond_parent(
    *,
    fake_gh: FakeGh,
    repo: GitHubRepo,
    parent: GitHubRepo | None,
    owner_login: str | None = None,
    name: str | None = None,
) -> None:
    """Answer `gh repo view` for `repo` with its owner's login and its name as GitHub has them, and its parent.

    The login and name default to `repo`'s; GitHub answers with its own spelling and, for a renamed repo, the new name.
    """
    answer: dict[str, object] = {
        "owner": {"login": repo.owner if owner_login is None else owner_login},
        "name": repo.name if name is None else name,
        "parent": None,
    }
    if parent is not None:
        answer["parent"] = {"name": parent.name, "owner": {"login": parent.owner}}
    fake_gh.respond(args=repo_view_args(repo), stdout=json.dumps(answer))
