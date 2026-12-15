import shlex
import shutil
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from faker import Faker

from ..fake_gh import FakeGh
from ..fake_gh import make_fake_gh
from ..fake_gh import make_missing_gh
from .helpers import GITHUB_HOST
from .helpers import HOOK_SCRIPT
from .helpers import PROJECT_ROOT
from .helpers import REMOTE_NAME
from .helpers import WITHOUT_DOT_GIT
from .helpers import GitHubRepo
from .helpers import Repos
from .helpers import commit
from .helpers import git
from .helpers import make_repos
from .helpers import move_base_on
from .helpers import pull_request_entry
from .helpers import repo_view_args
from .helpers import respond_base_tip
from .helpers import respond_parent
from .helpers import respond_pull_requests
from .helpers import run_hook

_BRANCH_REF_PREFIX = "refs/heads/"


def _random_branch_name() -> str:
    return f"branch-{uuid4().hex[:12]}"


def _random_github_repo(faker: Faker) -> GitHubRepo:
    return GitHubRepo(owner=faker.user_name(), name=f"repo-{uuid4().hex[:8]}")


def _hook_id() -> str:
    """Return the id `.pre-commit-config.yaml` gives the hook that runs this script, which is what SKIP has to name."""
    config = yaml.safe_load((PROJECT_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    script = str(HOOK_SCRIPT.relative_to(PROJECT_ROOT))
    ids = [hook["id"] for repo in config["repos"] for hook in repo["hooks"] if script in hook.get("entry", "")]
    assert len(ids) == 1
    hook_id = ids[0]
    assert isinstance(hook_id, str)
    return hook_id


def _random_token() -> str:
    return f"token-{uuid4().hex}"


def _random_user_name() -> str:
    return f"user-{uuid4().hex[:8]}"


def _branch_ref(repos: Repos) -> str:
    return f"{_BRANCH_REF_PREFIX}{repos.branch}"


def _branch_tip(repos: Repos) -> str:
    return git("rev-parse", "HEAD", cwd=repos.work)


def _printed_git_command(*, stderr: str, starting_with: str) -> list[str]:
    """Return the arguments of the git command a refusal prints on the line starting with `starting_with`."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip().startswith(starting_with)]
    assert len(lines) == 1, stderr
    return shlex.split(lines[0])[1:]


class TestGivenTheBranchHasAnOpenPullRequestInTheRepoItIsPushedTo:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.repos: Repos = make_repos(root=tmp_path, base=_random_branch_name(), branch=_random_branch_name())
        self.fake_gh: FakeGh = make_fake_gh(root=tmp_path)
        self.github_repo = _random_github_repo(faker)
        self.pr_number = faker.random_int(min=1, max=99999)
        self.pr_url = f"https://{GITHUB_HOST}/{self.github_repo.slug}/pull/{self.pr_number}"
        respond_parent(fake_gh=self.fake_gh, repo=self.github_repo, parent=None)
        respond_pull_requests(
            fake_gh=self.fake_gh,
            repo=self.github_repo,
            head_owner=self.github_repo.owner,
            branch=self.repos.branch,
            pages=[
                [
                    pull_request_entry(
                        number=self.pr_number, url=self.pr_url, base=self.repos.base, head=self.github_repo
                    )
                ]
            ],
        )

    def _shallow_clone_with_a_new_commit(self, tmp_path: Path) -> tuple[Path, str]:
        """Clone the branch at depth 1, so the base's tip is out of its sight, and commit on it."""
        shallow = tmp_path / "shallow"
        base_tip = git("rev-parse", self.repos.base, cwd=self.repos.other)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=base_tip)
        _ = git(
            "clone",
            "--depth",
            "1",
            "--branch",
            self.repos.branch,
            f"file://{self.repos.pushed_to}",
            str(shallow),
            cwd=tmp_path,
        )
        return shallow, commit(repo=shallow, message="on the shallow clone")

    def test_When_its_base_moved_on__Then_the_push_is_refused_naming_the_pull_request(self):
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr
        assert (
            f"    git fetch {self.github_repo.url} {self.repos.base}\n    git merge FETCH_HEAD\nthen repeat your push.\n"
            in result.stderr
        )
        assert f"SKIP={_hook_id()} <your git push command>" in result.stderr

    def test_When_its_base_moved_on_and_the_remote_fetches_from_another_repo_than_it_pushes_to__Then_running_the_refusal_s_commands_lets_the_push_through(
        self, tmp_path: Path
    ):
        stale_mirror = tmp_path / "stale-mirror.git"
        _ = git("clone", "--bare", str(self.repos.upstream), str(stale_mirror), cwd=tmp_path)
        _ = git("remote", "set-url", REMOTE_NAME, str(stale_mirror), cwd=self.repos.work)
        _ = git("remote", "set-url", "--push", REMOTE_NAME, self.github_repo.url, cwd=self.repos.work)
        _ = git("config", f"url.{self.repos.pushed_to}.insteadOf", self.github_repo.url, cwd=self.repos.work)
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)
        refused = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )
        _ = git(*_printed_git_command(stderr=refused.stderr, starting_with="git fetch "), cwd=self.repos.work)
        _ = git(*_printed_git_command(stderr=refused.stderr, starting_with="git merge "), cwd=self.repos.work)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert refused.returncode == 1
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "with_user_name",
        [pytest.param(True, id="user-name-and-token"), pytest.param(False, id="token-as-user-name")],
    )
    def test_When_its_base_moved_on_and_the_remote_url_carries_credentials__Then_the_refusal_names_the_pull_request_without_showing_them(
        self, with_user_name: bool
    ):
        token = _random_token()
        credentials = f"{_random_user_name()}:{token}" if with_user_name else token
        with_credentials = replace(self.github_repo, credentials=credentials)
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=with_credentials,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr
        assert f"git fetch {with_credentials.url_without_credentials} {self.repos.base}\n" in result.stderr
        assert token not in result.stderr

    @pytest.mark.parametrize(
        "with_user_name",
        [pytest.param(True, id="user-name-and-token"), pytest.param(False, id="token-as-user-name")],
    )
    @pytest.mark.parametrize(
        "tracing",
        [pytest.param("environment", id="traced-by-GIT_TRACE"), pytest.param("config", id="traced-by-trace2-config")],
    )
    def test_When_an_orphan_history_is_pushed_with_git_tracing_on_and_the_remote_with_credentials_cannot_be_listed__Then_the_refusal_names_the_remote_without_them(
        self, with_user_name: bool, tracing: str, tmp_path: Path
    ):
        # pre-commit gives no PRE_COMMIT_TO_REF for an orphan history, so the hook lists the remote to find the branch;
        # a git trace writes each command git runs, URL included, to stderr
        token = _random_token()
        credentials = f"{_random_user_name()}:{token}" if with_user_name else token
        with_credentials = replace(self.github_repo, credentials=credentials)
        tracing_env = {"GIT_TRACE": "1"}
        if tracing == "config":
            global_config = tmp_path / "gitconfig"
            _ = global_config.write_text("[trace2]\n\teventTarget = 2\n", encoding="utf-8")
            tracing_env = {"GIT_CONFIG_GLOBAL": str(global_config)}
        shutil.rmtree(self.repos.pushed_to)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=with_credentials,
            commit_pushed=None,
            remote_ref=_branch_ref(self.repos),
            extra_env=tracing_env,
        )

        assert result.returncode == 1
        assert f"git ls-remote {with_credentials.url_without_credentials} " in result.stderr
        assert token not in result.stderr

    @pytest.mark.parametrize(
        "url_form",
        [
            pytest.param("scp-style-ssh", id="git@host:owner/name.git"),
            pytest.param("ssh-url", id="ssh://git@host/owner/name.git"),
            pytest.param(f"https{WITHOUT_DOT_GIT}", id="https://host/owner/name"),
            pytest.param(f"scp-style-ssh{WITHOUT_DOT_GIT}", id="git@host:owner/name"),
            pytest.param(f"ssh-url{WITHOUT_DOT_GIT}", id="ssh://git@host/owner/name"),
            pytest.param("ssh-over-https-port", id="ssh://git@ssh.github.com:443/owner/name.git"),
        ],
    )
    def test_When_its_base_moved_on_and_the_remote_uses_another_url_form__Then_the_push_is_refused_naming_the_pull_request(
        self, url_form: str
    ):
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=replace(self.github_repo, url_form=url_form),
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr

    def test_When_its_base_moved_on_and_the_remote_url_cases_the_repo_differently_from_github__Then_the_push_is_refused_naming_the_pull_request(
        self,
    ):
        # GitHub matches owner and repo names in any case, so the remote URL may not use the case gh reports
        url_cased = replace(self.github_repo, owner=self.github_repo.owner.upper(), name=self.github_repo.name.upper())
        moved_tip = move_base_on(self.repos)
        respond_parent(
            fake_gh=self.fake_gh,
            repo=url_cased,
            parent=None,
            owner_login=self.github_repo.owner,
            name=self.github_repo.name,
        )
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=url_cased,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr
        assert f"git fetch {url_cased.url} {self.repos.base}\n    git merge FETCH_HEAD" in result.stderr

    def test_When_its_base_moved_on_and_its_pull_request_is_on_a_later_page__Then_the_push_is_refused_naming_the_pull_request(
        self, faker: Faker
    ):
        another_repo_entry = pull_request_entry(
            number=faker.random_int(min=1, max=99999),
            url=faker.url(),
            base=self.repos.base,
            head=_random_github_repo(faker),
        )
        respond_pull_requests(
            fake_gh=self.fake_gh,
            repo=self.github_repo,
            head_owner=self.github_repo.owner,
            branch=self.repos.branch,
            pages=[
                [another_repo_entry],
                [
                    pull_request_entry(
                        number=self.pr_number, url=self.pr_url, base=self.repos.base, head=self.github_repo
                    )
                ],
            ],
        )
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr

    def test_When_the_pushed_commit_has_merged_its_moved_on_base__Then_the_push_goes_through(self):
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)
        _ = git("fetch", REMOTE_NAME, cwd=self.repos.work)
        _ = git("merge", "--no-edit", f"{REMOTE_NAME}/{self.repos.base}", cwd=self.repos.work)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 0, result.stderr

    def test_When_its_base_moved_on_and_it_is_pushed_while_another_branch_is_checked_out__Then_the_refusal_switches_to_it_before_merging(
        self,
    ):
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)
        _ = git("switch", "--create", _random_branch_name(), cwd=self.repos.work)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=git("rev-parse", self.repos.branch, cwd=self.repos.work),
            remote_ref=_branch_ref(self.repos),
            local_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert (
            f"    git switch {self.repos.branch}\n    git fetch {self.github_repo.url} {self.repos.base}\n"
            "    git merge FETCH_HEAD\nthen repeat your push.\n"
        ) in result.stderr

    def test_When_an_orphan_history_is_pushed_over_it__Then_the_push_is_refused_naming_the_pull_request(self):
        # pre-commit gives no PRE_COMMIT_TO_REF when the pushed history's first commit not on the remote is a root
        _ = git("switch", "--orphan", _random_branch_name(), cwd=self.repos.work)
        _ = commit(repo=self.repos.work, message="orphan")
        _ = git("branch", "--move", "--force", self.repos.branch, cwd=self.repos.work)
        base_tip = git("rev-parse", self.repos.base, cwd=self.repos.other)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=base_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=None,
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr

    def test_When_pushed_from_a_shallow_clone_that_cannot_see_the_base__Then_the_push_is_refused_saying_to_unshallow_it(
        self, tmp_path: Path
    ):
        shallow, pushed = self._shallow_clone_with_a_new_commit(tmp_path)

        result = run_hook(
            repos=replace(self.repos, work=shallow),
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=pushed,
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"    git fetch --unshallow {REMOTE_NAME}\nthen repeat your push.\n" in result.stderr
        assert f"SKIP={_hook_id()} <your git push command>" in result.stderr

    def test_When_pushed_from_a_shallow_clone_straight_to_a_url_with_credentials__Then_the_unshallow_command_names_the_url_without_them(
        self, tmp_path: Path
    ):
        # pushing to a URL rather than a named remote, git hands the hook that URL as the remote's name too
        token = _random_token()
        with_credentials = replace(self.github_repo, credentials=f"{_random_user_name()}:{token}")
        shallow, pushed = self._shallow_clone_with_a_new_commit(tmp_path)

        result = run_hook(
            repos=replace(self.repos, work=shallow),
            fake_gh=self.fake_gh,
            pushed_to=with_credentials,
            commit_pushed=pushed,
            remote_ref=_branch_ref(self.repos),
            extra_env={"PRE_COMMIT_REMOTE_NAME": with_credentials.url},
        )

        assert result.returncode == 1
        assert f"    git fetch --unshallow {with_credentials.url_without_credentials}\n" in result.stderr
        assert token not in result.stderr

    def test_When_its_base_moved_on_and_the_remote_url_names_the_repo_before_a_rename__Then_the_push_is_refused_naming_the_pull_request(
        self,
    ):
        # gh follows GitHub's redirect from a renamed repo's old name and answers with the current one
        before_rename = replace(self.github_repo, name=f"repo-{uuid4().hex[:8]}")
        moved_tip = move_base_on(self.repos)
        respond_parent(fake_gh=self.fake_gh, repo=before_rename, parent=None, name=self.github_repo.name)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=before_rename,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr

    def test_When_its_base_moved_on_and_a_commit_rather_than_a_branch_is_pushed__Then_the_refusal_says_to_merge_on_a_new_branch_and_push_that(
        self,
    ):
        # git hands the hook the push's source as typed, here a commit, which a merge into any branch leaves as it is
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.github_repo, base=self.repos.base, sha=moved_tip)
        pushed = _branch_tip(self.repos)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=pushed,
            remote_ref=_branch_ref(self.repos),
            local_ref=pushed,
        )

        assert result.returncode == 1
        assert (
            f"    git switch --create <new-branch> {pushed}\n"
            f"    git fetch {self.github_repo.url} {self.repos.base}\n"
            "    git merge FETCH_HEAD\n"
            f"    git push {REMOTE_NAME} HEAD:{self.repos.branch}\n"
        ) in result.stderr


class TestGivenTheBranchHasAnOpenPullRequestWhoseBaseNameHasAUrlReservedCharacter:
    def test_When_the_branch_contains_the_base_s_tip__Then_the_push_goes_through(self, faker: Faker, tmp_path: Path):
        # "#" would end a URL's path, so an unencoded API path would name a different branch
        base = f"{_random_branch_name()}#{_random_branch_name()}"
        repos = make_repos(root=tmp_path, base=base, branch=_random_branch_name())
        fake_gh = make_fake_gh(root=tmp_path)
        github_repo = _random_github_repo(faker)
        respond_parent(fake_gh=fake_gh, repo=github_repo, parent=None)
        respond_pull_requests(
            fake_gh=fake_gh,
            repo=github_repo,
            head_owner=github_repo.owner,
            branch=repos.branch,
            pages=[
                [
                    pull_request_entry(
                        number=faker.random_int(min=1, max=99999), url=faker.url(), base=base, head=github_repo
                    )
                ]
            ],
        )
        respond_base_tip(fake_gh=fake_gh, repo=github_repo, base=base, sha=git("rev-parse", base, cwd=repos.other))

        result = run_hook(
            repos=repos,
            fake_gh=fake_gh,
            pushed_to=github_repo,
            commit_pushed=_branch_tip(repos),
            remote_ref=_branch_ref(repos),
        )

        assert result.returncode == 0, result.stderr


class TestGivenTheBranchHasAnOpenPullRequestWhoseBaseNameHasAShellSpecialCharacter:
    def test_When_its_base_moved_on__Then_the_refusal_s_fetch_command_quotes_the_base(
        self, faker: Faker, tmp_path: Path
    ):
        # unquoted, a shell would expand "$" in a pasted command and fetch some other branch
        base = f"{_random_branch_name()}-$USER"
        repos = make_repos(root=tmp_path, base=base, branch=_random_branch_name())
        fake_gh = make_fake_gh(root=tmp_path)
        github_repo = _random_github_repo(faker)
        respond_parent(fake_gh=fake_gh, repo=github_repo, parent=None)
        respond_pull_requests(
            fake_gh=fake_gh,
            repo=github_repo,
            head_owner=github_repo.owner,
            branch=repos.branch,
            pages=[
                [
                    pull_request_entry(
                        number=faker.random_int(min=1, max=99999), url=faker.url(), base=base, head=github_repo
                    )
                ]
            ],
        )
        moved_tip = move_base_on(repos)
        respond_base_tip(fake_gh=fake_gh, repo=github_repo, base=base, sha=moved_tip)

        result = run_hook(
            repos=repos,
            fake_gh=fake_gh,
            pushed_to=github_repo,
            commit_pushed=_branch_tip(repos),
            remote_ref=_branch_ref(repos),
        )

        assert result.returncode == 1
        assert f"git fetch {github_repo.url} '{base}'\n" in result.stderr


class TestGivenTheBranchHasNoOpenPullRequest:
    def test_When_its_base_moved_on__Then_the_push_goes_through(self, faker: Faker, tmp_path: Path):
        repos = make_repos(root=tmp_path, base=_random_branch_name(), branch=_random_branch_name())
        fake_gh = make_fake_gh(root=tmp_path)
        github_repo = _random_github_repo(faker)
        respond_parent(fake_gh=fake_gh, repo=github_repo, parent=None)
        respond_pull_requests(
            fake_gh=fake_gh, repo=github_repo, head_owner=github_repo.owner, branch=repos.branch, pages=[[]]
        )
        _ = move_base_on(repos)

        result = run_hook(
            repos=repos,
            fake_gh=fake_gh,
            pushed_to=github_repo,
            commit_pushed=_branch_tip(repos),
            remote_ref=_branch_ref(repos),
        )

        assert result.returncode == 0, result.stderr


class TestGivenOnlyASameNamedBranchInAnotherRepoHasAnOpenPullRequest:
    def test_When_its_base_moved_on__Then_the_push_goes_through(self, faker: Faker, tmp_path: Path):
        repos = make_repos(root=tmp_path, base=_random_branch_name(), branch=_random_branch_name())
        fake_gh = make_fake_gh(root=tmp_path)
        github_repo = _random_github_repo(faker)
        respond_parent(fake_gh=fake_gh, repo=github_repo, parent=None)
        respond_pull_requests(
            fake_gh=fake_gh,
            repo=github_repo,
            head_owner=github_repo.owner,
            branch=repos.branch,
            pages=[
                [
                    pull_request_entry(
                        number=faker.random_int(min=1, max=99999),
                        url=faker.url(),
                        base=repos.base,
                        head=_random_github_repo(faker),
                    )
                ]
            ],
        )
        moved_tip = move_base_on(repos)
        respond_base_tip(fake_gh=fake_gh, repo=github_repo, base=repos.base, sha=moved_tip)

        result = run_hook(
            repos=repos,
            fake_gh=fake_gh,
            pushed_to=github_repo,
            commit_pushed=_branch_tip(repos),
            remote_ref=_branch_ref(repos),
        )

        assert result.returncode == 0, result.stderr


class TestGivenTheBranchIsPushedToAForkWithAnOpenPullRequestInItsParent:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.repos: Repos = make_repos(
            root=tmp_path, base=_random_branch_name(), branch=_random_branch_name(), fork=True
        )
        self.fake_gh: FakeGh = make_fake_gh(root=tmp_path)
        self.fork = _random_github_repo(faker)
        self.parent = _random_github_repo(faker)
        self.pr_number = faker.random_int(min=1, max=99999)
        self.pr_url = f"https://{GITHUB_HOST}/{self.parent.slug}/pull/{self.pr_number}"
        respond_parent(fake_gh=self.fake_gh, repo=self.fork, parent=self.parent)
        respond_pull_requests(
            fake_gh=self.fake_gh, repo=self.fork, head_owner=self.fork.owner, branch=self.repos.branch, pages=[[]]
        )
        respond_pull_requests(
            fake_gh=self.fake_gh,
            repo=self.parent,
            head_owner=self.fork.owner,
            branch=self.repos.branch,
            pages=[[pull_request_entry(number=self.pr_number, url=self.pr_url, base=self.repos.base, head=self.fork)]],
        )

    def test_When_the_parent_s_base_moved_on_but_the_fork_s_did_not__Then_the_push_is_refused_naming_the_pull_request(
        self,
    ):
        moved_tip = move_base_on(self.repos)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.parent, base=self.repos.base, sha=moved_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.fork,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr
        assert f"git fetch {self.parent.url} {self.repos.base}\n    git merge FETCH_HEAD" in result.stderr

    def test_When_an_orphan_history_is_pushed_over_it_through_a_remote_that_fetches_from_the_parent__Then_the_push_is_refused_naming_the_pull_request(
        self,
    ):
        # pre-commit gives no PRE_COMMIT_TO_REF for an orphan history, and only the fork, where the push goes, has the
        # branch
        _ = git("remote", "set-url", REMOTE_NAME, str(self.repos.upstream), cwd=self.repos.work)
        _ = git("remote", "set-url", "--push", REMOTE_NAME, str(self.repos.pushed_to), cwd=self.repos.work)
        _ = git("switch", "--orphan", _random_branch_name(), cwd=self.repos.work)
        _ = commit(repo=self.repos.work, message="orphan")
        _ = git("branch", "--move", "--force", self.repos.branch, cwd=self.repos.work)
        base_tip = git("rev-parse", self.repos.base, cwd=self.repos.other)
        respond_base_tip(fake_gh=self.fake_gh, repo=self.parent, base=self.repos.base, sha=base_tip)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.fork,
            commit_pushed=None,
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"#{self.pr_number}" in result.stderr


class TestGivenGhCannotAnswer:
    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path):
        self.faker = faker
        self.repos: Repos = make_repos(root=tmp_path, base=_random_branch_name(), branch=_random_branch_name())
        self.fake_gh: FakeGh = make_fake_gh(root=tmp_path)
        self.github_repo = _random_github_repo(faker)

    def test_When_gh_is_not_installed__Then_the_push_is_refused_saying_to_install_it_and_log_in(self, tmp_path: Path):
        missing = tmp_path / "missing"
        missing.mkdir()
        missing_gh = make_missing_gh(root=missing)

        result = run_hook(
            repos=self.repos,
            fake_gh=missing_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert "https://cli.github.com" in result.stderr
        assert "gh auth login" in result.stderr
        assert f"SKIP={_hook_id()} <your git push command>" in result.stderr

    def test_When_gh_is_not_logged_in__Then_the_push_is_refused_saying_to_log_in(self):
        self.fake_gh.respond(args=repo_view_args(self.github_repo), stderr=self.faker.sentence(), exit_code=1)
        self.fake_gh.respond(args=["auth", "status", "--hostname", GITHUB_HOST], exit_code=1)

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert f"gh auth login --hostname {GITHUB_HOST}" in result.stderr

    def test_When_a_gh_call_fails_while_logged_in__Then_the_push_is_refused_with_gh_s_error(self):
        gh_error = self.faker.sentence()
        self.fake_gh.respond(args=repo_view_args(self.github_repo), stderr=gh_error, exit_code=1)
        self.fake_gh.respond(args=["auth", "status", "--hostname", GITHUB_HOST])

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert gh_error in result.stderr

    def test_When_pushing_a_tag__Then_the_push_goes_through_without_asking_gh(self):
        tag = f"v{self.faker.random_int(min=0, max=99)}.{self.faker.random_int(min=0, max=99)}"
        tagged_commit = commit(repo=self.repos.work, message="tagged")

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=tagged_commit,
            remote_ref=f"refs/tags/{tag}",
        )

        assert result.returncode == 0, result.stderr
        assert self.fake_gh.calls() == []

    def test_When_the_push_creates_the_branch_from_a_history_with_no_commit_on_the_remote__Then_the_push_goes_through_without_asking_gh(
        self,
    ):
        # pre-commit gives no PRE_COMMIT_TO_REF when the pushed history's first commit not on the remote is a root,
        # as in a new repository's first push
        new_branch = _random_branch_name()
        _ = git("switch", "--orphan", new_branch, cwd=self.repos.work)
        _ = commit(repo=self.repos.work, message="first")

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=self.github_repo,
            commit_pushed=None,
            remote_ref=f"{_BRANCH_REF_PREFIX}{new_branch}",
        )

        assert result.returncode == 0, result.stderr
        assert self.fake_gh.calls() == []

    def test_When_the_push_remote_is_not_on_github__Then_the_push_is_refused_naming_its_url(self):
        local_remote = replace(self.github_repo, url_form="local-path")

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=local_remote,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert local_remote.url in result.stderr

    def test_When_the_push_remote_is_not_on_github_and_its_url_carries_credentials__Then_the_refusal_names_its_url_without_them(
        self,
    ):
        token = _random_token()
        http_remote = replace(self.github_repo, url_form="http", credentials=f"{_random_user_name()}:{token}")

        result = run_hook(
            repos=self.repos,
            fake_gh=self.fake_gh,
            pushed_to=http_remote,
            commit_pushed=_branch_tip(self.repos),
            remote_ref=_branch_ref(self.repos),
        )

        assert result.returncode == 1
        assert http_remote.url_without_credentials in result.stderr
        assert token not in result.stderr


class TestGivenOnlyAPullRequestFromADeletedForkHasTheSameBranchName:
    def test_When_its_base_moved_on__Then_the_push_goes_through(self, faker: Faker, tmp_path: Path):
        repos = make_repos(root=tmp_path, base=_random_branch_name(), branch=_random_branch_name())
        fake_gh = make_fake_gh(root=tmp_path)
        github_repo = _random_github_repo(faker)
        respond_parent(fake_gh=fake_gh, repo=github_repo, parent=None)
        deleted_fork_entry = pull_request_entry(
            number=faker.random_int(min=1, max=99999), url=faker.url(), base=repos.base, head=None
        )
        respond_pull_requests(
            fake_gh=fake_gh,
            repo=github_repo,
            head_owner=github_repo.owner,
            branch=repos.branch,
            pages=[[deleted_fork_entry]],
        )
        moved_tip = move_base_on(repos)
        respond_base_tip(fake_gh=fake_gh, repo=github_repo, base=repos.base, sha=moved_tip)

        result = run_hook(
            repos=repos,
            fake_gh=fake_gh,
            pushed_to=github_repo,
            commit_pushed=_branch_tip(repos),
            remote_ref=_branch_ref(repos),
        )

        assert result.returncode == 0, result.stderr
