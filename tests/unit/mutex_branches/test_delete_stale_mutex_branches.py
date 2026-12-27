from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from ..hooks.helpers import REMOTE_NAME
from ..hooks.helpers import commit
from ..hooks.helpers import git
from ..hooks.helpers import make_repos
from .helpers import OLDEST_LIVE_AGE
from .helpers import YOUNGEST_DEAD_AGE
from .helpers import branches
from .helpers import commit_queue
from .helpers import path_where_git_push_comes_second
from .helpers import push_mutex_branch
from .helpers import refuse_to_delete
from .helpers import run_cleanup
from .helpers import ticket


def _random_branch_name() -> str:
    return f"branch-{uuid4().hex[:12]}"


def _random_mutex_branch_name() -> str:
    return f"mutex-{uuid4().hex[:12]}"


class TestWhenCleaningUpMutexBranches:
    @pytest.fixture(autouse=True)
    def _setup(self, tmp_path: Path):
        self.repos = make_repos(root=tmp_path, base=_random_branch_name(), branch=_random_branch_name())
        self.remote = self.repos.upstream
        # as actions/checkout does by default: only the newest commit of one branch
        self.checkout = tmp_path / "checkout"
        _ = git(
            "clone", "--depth", "1", "--branch", self.repos.base, self.remote.as_uri(), str(self.checkout), cwd=tmp_path
        )

    @pytest.mark.parametrize(
        "end_of_name",
        [
            pytest.param("", id="name-without-a-slash"),
            pytest.param(f"/{uuid4().hex}", id="name-with-a-slash-as-in-a-docker-image-name"),
        ],
    )
    def test_Given_no_job_holds_or_waits_for_the_lock__Then_its_branch_is_deleted_and_the_log_names_it(
        self, end_of_name: str
    ):
        mutex_branch = _random_mutex_branch_name() + end_of_name
        push_mutex_branch(repo=self.repos.work, branch=mutex_branch, queue="")
        assert mutex_branch in branches(self.remote)

        result = run_cleanup(checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert mutex_branch not in branches(self.remote)
        assert mutex_branch in result.stdout

    def test_Given_a_job_may_still_hold_the_lock__Then_its_branch_is_kept(self):
        mutex_branch = _random_mutex_branch_name()
        push_mutex_branch(repo=self.repos.work, branch=mutex_branch, queue=ticket(age=OLDEST_LIVE_AGE))

        result = run_cleanup(checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert mutex_branch in branches(self.remote)

    @pytest.mark.parametrize(
        "suffix",
        [
            pytest.param("-default", id="ticket-with-a-suffix"),
            pytest.param("", id="ticket-from-before-v1.0.0-alpha.10-of-the-action"),
        ],
    )
    def test_Given_the_job_holding_the_lock_must_have_died__Then_its_branch_is_deleted(self, suffix: str):
        mutex_branch = _random_mutex_branch_name()
        dead_job = ticket(age=YOUNGEST_DEAD_AGE, suffix=suffix)
        push_mutex_branch(repo=self.repos.work, branch=mutex_branch, queue=dead_job)
        assert mutex_branch in branches(self.remote)

        result = run_cleanup(checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert mutex_branch not in branches(self.remote)

    def test_Given_a_job_may_still_wait_behind_one_that_must_have_died__Then_its_branch_is_kept(self):
        mutex_branch = _random_mutex_branch_name()
        dead_job = ticket(age=YOUNGEST_DEAD_AGE)
        waiting_job = ticket(age=OLDEST_LIVE_AGE)
        push_mutex_branch(repo=self.repos.work, branch=mutex_branch, queue=dead_job + waiting_job)

        result = run_cleanup(checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert mutex_branch in branches(self.remote)

    def test_Given_a_branch_of_code_is_named_like_a_mutex_branch__Then_it_is_kept(self):
        code_branch = _random_mutex_branch_name()
        _ = git("push", REMOTE_NAME, f"{self.repos.branch}:refs/heads/{code_branch}", cwd=self.repos.work)

        result = run_cleanup(checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert code_branch in branches(self.remote)

    def test_Given_a_branch_of_code_holds_a_free_locks_queue_file_too__Then_it_is_kept(self):
        code_branch = _random_mutex_branch_name()
        push_mutex_branch(repo=self.repos.work, branch=code_branch, queue="")
        code_file = f"{uuid4().hex}.py"
        (self.repos.work / code_file).touch()
        _ = git("add", code_file, cwd=self.repos.work)
        _ = commit(repo=self.repos.work, message="code")
        _ = git("push", REMOTE_NAME, code_branch, cwd=self.repos.work)

        result = run_cleanup(checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert code_branch in branches(self.remote)

    def test_Given_a_job_asks_for_the_lock_after_its_queue_was_found_empty__Then_its_branch_is_kept(
        self, tmp_path: Path
    ):
        mutex_branch = _random_mutex_branch_name()
        push_mutex_branch(repo=self.repos.work, branch=mutex_branch, queue="")
        commit_queue(repo=self.repos.work, queue=ticket(age=timedelta(0)))
        path = path_where_git_push_comes_second(
            first_push_from=self.repos.work, branch=mutex_branch, folder=tmp_path / "bin"
        )

        result = run_cleanup(checkout=self.checkout, path=path)

        assert result.returncode == 0, result.stderr
        assert mutex_branch in branches(self.remote)

    def test_Given_the_remote_refuses_to_delete_a_branch__Then_the_rest_are_deleted_and_it_fails_naming_that_branch(
        self,
    ):
        # git lists branches by name, so the refused one is tried first
        refused_branch, other_branch = sorted([_random_mutex_branch_name(), _random_mutex_branch_name()])
        push_mutex_branch(repo=self.repos.work, branch=refused_branch, queue="")
        push_mutex_branch(repo=self.repos.work, branch=other_branch, queue="")
        refuse_to_delete(remote=self.remote, branch=refused_branch)
        assert other_branch in branches(self.remote)

        result = run_cleanup(checkout=self.checkout)

        assert other_branch not in branches(self.remote)
        assert result.returncode == 1
        assert result.stderr.splitlines()[-1].endswith(refused_branch)

    @pytest.mark.parametrize(
        "not_a_ticket",
        [
            pytest.param("\n", id="blank-line-has-no-parts"),
            pytest.param(f"{uuid4().hex}-not-a-time\n", id="second-part-is-not-a-time"),
            pytest.param("1-1000000000-1junk\n", id="starts-like-an-old-ticket"),
            pytest.param(f"1-{'9' * 400}-1\n", id="time-is-too-large-for-a-float"),
        ],
    )
    def test_Given_a_queue_holds_something_other_than_tickets__Then_the_rest_are_deleted_and_it_fails_naming_that_branch(
        self, not_a_ticket: str
    ):
        # git lists branches by name, so the one that can't be read is checked first
        unreadable_branch, other_branch = sorted([_random_mutex_branch_name(), _random_mutex_branch_name()])
        push_mutex_branch(repo=self.repos.work, branch=unreadable_branch, queue=not_a_ticket)
        push_mutex_branch(repo=self.repos.work, branch=other_branch, queue="")
        assert other_branch in branches(self.remote)

        result = run_cleanup(checkout=self.checkout)

        branches_left = branches(self.remote)

        assert other_branch not in branches_left
        assert unreadable_branch in branches_left
        assert result.returncode == 1
        assert result.stderr.splitlines()[-1].endswith(unreadable_branch)

    def test_Given_the_remote_has_no_mutex_branches__Then_it_succeeds_leaving_every_branch_as_it_was(self):
        branches_before = branches(self.remote)

        result = run_cleanup(checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert branches(self.remote) == branches_before
