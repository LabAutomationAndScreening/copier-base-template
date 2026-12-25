import random
from pathlib import Path
from uuid import uuid4

import pytest

from ..hooks.helpers import REMOTE_NAME
from ..hooks.helpers import Repos
from ..hooks.helpers import commit
from ..hooks.helpers import git
from ..hooks.helpers import make_repos
from .helpers import refs
from .helpers import run_git_tag


def _random_version() -> str:
    return ".".join(str(random.randint(0, 999)) for _ in range(3))


def _random_branch_name() -> str:
    return f"branch-{uuid4().hex[:12]}"


def _shallow_checkout(*, repos: Repos, root: Path) -> Path:
    """Clone the branch as actions/checkout does by default: its newest commit only, and no tags."""
    checkout = root / "checkout"
    _ = git(
        "clone", "--depth", "1", "--no-tags", "--branch", repos.branch, repos.upstream.as_uri(), str(checkout), cwd=root
    )
    return checkout


class _ReleaseSetup:
    @pytest.fixture(autouse=True)
    def _setup(self, tmp_path: Path):
        self.version = _random_version()
        self.tag = f"v{self.version}"
        self.repos = make_repos(root=tmp_path, base=_random_branch_name(), branch=_random_branch_name())
        self.checkout = _shallow_checkout(repos=self.repos, root=tmp_path)
        self.root = tmp_path

    def _add_another_remote(self) -> tuple[str, Path]:
        """Give the checkout a second remote, a copy of the first, and return its name and its repository."""
        name = f"remote-{uuid4().hex[:8]}"
        repo = self.root / f"{name}.git"
        _ = git("clone", "--bare", str(self.repos.upstream), str(repo), cwd=self.root)
        _ = git("remote", "add", name, str(repo), cwd=self.checkout)
        return name, repo


class TestWhenConfirmingTheTagIsNotPresent(_ReleaseSetup):
    def test_Given_only_the_remote_has_the_tag__Then_it_fails_naming_the_tag_and_the_remote(self):
        _ = git("push", REMOTE_NAME, f"HEAD:refs/tags/{self.tag}", cwd=self.repos.work)
        assert git("tag", "--list", cwd=self.checkout) == ""

        result = run_git_tag("--version", self.version, "--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode == 1
        assert f"{self.tag!r} already exists" in result.stderr
        assert repr(REMOTE_NAME) in result.stderr

    def test_Given_the_remote_does_not_have_the_tag__Then_it_succeeds_leaving_every_ref_as_it_was(self):
        remote_refs = refs(self.repos.upstream)
        local_refs = refs(self.checkout)

        result = run_git_tag("--version", self.version, "--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert refs(self.repos.upstream) == remote_refs
        assert refs(self.checkout) == local_refs

    def test_Given_the_remote_cannot_be_reached__Then_it_fails_with_gits_error_instead_of_saying_the_tag_exists(self):
        missing_repo = self.root / f"missing-{uuid4().hex[:8]}"
        _ = git("remote", "set-url", REMOTE_NAME, str(missing_repo), cwd=self.checkout)

        result = run_git_tag("--version", self.version, "--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode == 1
        assert str(missing_repo) in result.stderr
        assert "already exists" not in result.stderr
        assert repr(self.tag) in result.stderr
        assert repr(REMOTE_NAME) in result.stderr

    @pytest.mark.parametrize(
        "similar_ref",
        [
            pytest.param("refs/tags/prefix/{tag}", id="tag-whose-last-path-segment-is-the-tag"),
            pytest.param("refs/heads/{tag}", id="branch-named-like-the-tag"),
            pytest.param("refs/heads/refs/tags/{tag}", id="branch-named-like-the-tags-full-ref"),
        ],
    )
    def test_Given_the_remote_only_has_a_ref_with_a_similar_name__Then_it_succeeds(self, similar_ref: str):
        _ = git("push", REMOTE_NAME, f"HEAD:{similar_ref.format(tag=self.tag)}", cwd=self.repos.work)

        result = run_git_tag("--version", self.version, "--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode == 0, result.stderr

    def test_Given_only_the_checkout_has_the_tag__Then_it_succeeds(self):
        _ = git("tag", self.tag, cwd=self.checkout)

        result = run_git_tag("--version", self.version, "--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode == 0, result.stderr

    def test_Given_the_remote_has_the_tag__When_the_version_already_starts_with_v__Then_it_fails_naming_the_tag(self):
        _ = git("push", REMOTE_NAME, f"HEAD:refs/tags/{self.tag}", cwd=self.repos.work)

        result = run_git_tag("--version", f"v{self.version}", "--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode == 1
        assert f"{self.tag!r} already exists" in result.stderr

    def test_Given_only_another_remote_has_the_tag__When_that_remote_is_named__Then_it_fails_naming_that_remote(self):
        other_name, other_remote = self._add_another_remote()
        _ = git("push", str(other_remote), f"HEAD:refs/tags/{self.tag}", cwd=self.repos.work)

        result = run_git_tag(
            "--version", self.version, "--confirm-tag-not-present", "--remote", other_name, checkout=self.checkout
        )

        assert result.returncode == 1
        assert f"{self.tag!r} already exists" in result.stderr
        assert repr(other_name) in result.stderr

    def test_When_the_named_remote_does_not_exist__Then_it_fails_naming_that_remote(self):
        missing_name = f"remote-{uuid4().hex[:8]}"

        result = run_git_tag(
            "--version", self.version, "--confirm-tag-not-present", "--remote", missing_name, checkout=self.checkout
        )

        assert result.returncode == 1
        assert f"remote {missing_name!r}" in result.stderr


class TestWhenPushingTheTagToTheRemote(_ReleaseSetup):
    def test_Given_the_remote_does_not_have_the_tag__Then_the_remote_gains_it_on_the_checked_out_commit(self):
        checked_out_commit = git("rev-parse", "HEAD", cwd=self.checkout)
        remote_refs = refs(self.repos.upstream)

        result = run_git_tag("--version", self.version, "--push-tag-to-remote", checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert refs(self.repos.upstream) == remote_refs | {f"refs/tags/{self.tag}": checked_out_commit}

    @pytest.mark.parametrize(
        "tagged_revision",
        [
            pytest.param("HEAD", id="on-the-checked-out-commit"),
            pytest.param("HEAD~1", id="on-another-commit"),
        ],
    )
    def test_Given_the_remote_has_the_tag__Then_it_fails_leaving_the_remote_as_it_was(self, tagged_revision: str):
        _ = git("push", REMOTE_NAME, f"{tagged_revision}:refs/tags/{self.tag}", cwd=self.repos.work)
        remote_refs = refs(self.repos.upstream)

        result = run_git_tag("--version", self.version, "--push-tag-to-remote", checkout=self.checkout)

        assert result.returncode == 1
        assert f"{self.tag!r} already exists" in result.stderr
        assert repr(REMOTE_NAME) in result.stderr
        assert refs(self.repos.upstream) == remote_refs

    def test_When_the_named_remote_declines_the_push__Then_it_fails_naming_that_remote_with_its_reason(self):
        reason = f"declined-{uuid4().hex}"
        other_name, other_remote = self._add_another_remote()
        hook = other_remote / "hooks" / "pre-receive"
        _ = hook.write_text(f"#!/bin/sh\necho {reason}\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)

        result = run_git_tag(
            "--version", self.version, "--push-tag-to-remote", "--remote", other_name, checkout=self.checkout
        )

        assert result.returncode == 1
        assert reason in result.stderr
        assert repr(self.tag) in result.stderr
        assert f"remote {other_name!r}" in result.stderr

    def test_Given_a_local_branch_with_the_tags_name_on_another_commit__Then_the_remote_gains_only_the_tag(self):
        _ = git("branch", self.tag, cwd=self.checkout)
        checked_out_commit = commit(repo=self.checkout, message="after the branch")
        remote_refs = refs(self.repos.upstream)

        result = run_git_tag("--version", self.version, "--push-tag-to-remote", checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert refs(self.repos.upstream) == remote_refs | {f"refs/tags/{self.tag}": checked_out_commit}

    def test_Given_git_is_configured_to_push_annotated_tags_along__Then_the_remote_gains_only_the_tag(self):
        other_tag = f"other-{uuid4().hex[:8]}"
        _ = git("tag", "--annotate", "--message", "annotated", other_tag, cwd=self.checkout)
        _ = git("config", "push.followTags", "true", cwd=self.checkout)
        remote_refs = refs(self.repos.upstream)

        result = run_git_tag("--version", self.version, "--push-tag-to-remote", checkout=self.checkout)

        assert result.returncode == 0, result.stderr
        assert refs(self.repos.upstream).keys() == remote_refs.keys() | {f"refs/tags/{self.tag}"}

    def test_When_another_remote_is_named__Then_that_remote_gains_the_tag_and_the_default_one_does_not(self):
        other_name, other_remote = self._add_another_remote()
        checked_out_commit = git("rev-parse", "HEAD", cwd=self.checkout)
        default_remote_refs = refs(self.repos.upstream)

        result = run_git_tag(
            "--version", self.version, "--push-tag-to-remote", "--remote", other_name, checkout=self.checkout
        )

        assert result.returncode == 0, result.stderr
        assert refs(other_remote)[f"refs/tags/{self.tag}"] == checked_out_commit
        assert refs(self.repos.upstream) == default_remote_refs


class TestArgumentValidation(_ReleaseSetup):
    def test_When_both_modes_are_given__Then_it_fails_naming_both_and_leaving_the_remote_as_it_was(self):
        remote_refs = refs(self.repos.upstream)

        result = run_git_tag(
            "--version", self.version, "--confirm-tag-not-present", "--push-tag-to-remote", checkout=self.checkout
        )

        assert result.returncode != 0
        error = result.stderr.splitlines()[-1]

        assert "--confirm-tag-not-present" in error
        assert "--push-tag-to-remote" in error
        assert refs(self.repos.upstream) == remote_refs

    def test_When_no_mode_is_given__Then_it_fails_naming_both(self):
        result = run_git_tag("--version", self.version, checkout=self.checkout)

        assert result.returncode != 0
        error = result.stderr.splitlines()[-1]

        assert "--confirm-tag-not-present" in error
        assert "--push-tag-to-remote" in error

    def test_When_no_version_is_given__Then_it_fails_naming_the_option(self):
        result = run_git_tag("--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode != 0
        assert "--version" in result.stderr.splitlines()[-1]

    @pytest.mark.parametrize(
        "version",
        [
            pytest.param("", id="empty-as-from-an-unset-shell-variable"),
            pytest.param("v", id="only-the-tag-prefix"),
        ],
    )
    def test_When_the_version_has_nothing_in_it__Then_it_fails_naming_the_option(self, version: str):
        result = run_git_tag("--version", version, "--confirm-tag-not-present", checkout=self.checkout)

        assert result.returncode != 0
        assert "--version" in result.stderr.splitlines()[-1]
