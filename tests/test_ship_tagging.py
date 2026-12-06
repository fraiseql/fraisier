"""``fraisier ship`` tags the commit that lands the version (real git, fake gh).

Every repository here is a temporary clone of a temporary bare origin, and
``gh`` is the recording fake from ``tests/fixtures/ship_repo.py``.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from click.testing import CliRunner

from fraisier.cli import main

if TYPE_CHECKING:
    from tests.fixtures.ship_repo import FakeGh, ShipRepo


def _ship(repo: ShipRepo, monkeypatch, *args: str):
    monkeypatch.chdir(repo.work)
    return CliRunner().invoke(
        main,
        ["-c", str(repo.work / "fraises.yaml"), "ship", *args],
        catch_exceptions=False,
    )


def _configure(repo: ShipRepo, ship_yaml: str) -> None:
    (repo.work / "fraises.yaml").write_text(
        f"fraises: {{}}\nship:\n  checks: []\n{ship_yaml}"
    )
    repo.git("commit", "-q", "-am", "chore: ship config")
    repo.push()


class TestDirectPush:
    def test_tags_the_release_commit_and_pushes_it(self, ship_repo, monkeypatch):
        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        head = ship_repo.remote_head()
        assert ship_repo.git("log", "-1", "--format=%s", head) == "release: v1.0.1"
        assert ship_repo.remote_tags() == {"v1.0.1": head}
        assert ship_repo.local_tags() == {"v1.0.1": head}
        # Annotated, not lightweight.
        assert ship_repo.git("cat-file", "-t", "v1.0.1") == "tag"
        assert "Tagged v1.0.1" in result.output

    def test_no_tag_flag_creates_no_tag(self, ship_repo, monkeypatch):
        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy", "--no-tag")

        assert result.exit_code == 0, result.output
        assert ship_repo.git("log", "-1", "--format=%s", "origin/main") == (
            "release: v1.0.1"
        )
        assert ship_repo.remote_tags() == {}
        assert ship_repo.local_tags() == {}

    def test_ship_tag_false_in_config_creates_no_tag(self, ship_repo, monkeypatch):
        _configure(ship_repo, "  tag: false\n")

        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert ship_repo.remote_tags() == {}

    def test_no_bump_tags_where_the_version_landed(self, ship_repo, monkeypatch):
        landed = ship_repo.set_version("1.0.1")
        ship_repo.other_commit("docs")
        ship_repo.push()
        (ship_repo.work / "notes.txt").write_text("more")
        ship_repo.git("add", "notes.txt")

        result = _ship(ship_repo, monkeypatch, "--no-bump", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert ship_repo.remote_tags() == {"v1.0.1": landed}

    def test_existing_tag_is_not_moved(self, ship_repo, monkeypatch):
        old = ship_repo.git("rev-parse", "HEAD")
        ship_repo.git("tag", "-a", "-m", "x", "v1.0.1", old)
        ship_repo.git("push", "-q", "origin", "v1.0.1")

        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert ship_repo.remote_tags() == {"v1.0.1": old}
        assert "already exists" in result.output

    def test_failed_tag_push_only_warns(self, ship_repo, monkeypatch):
        hook = ship_repo.remote / "hooks" / "pre-receive"
        hook.write_text(
            "#!/bin/sh\n"
            "while read old new ref; do\n"
            '  case "$ref" in refs/tags/*) echo "tags refused" >&2; exit 1;; esac\n'
            "done\n"
        )
        hook.chmod(0o755)

        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert "Shipped v1.0.1" in result.output
        assert "Warning: tag v1.0.1 was not created" in result.output
        assert "fraisier version tag --ref origin/main --push" in result.output
        # The branch went out; no tag anywhere, not even a stray local one.
        assert ship_repo.git("log", "-1", "--format=%s", "origin/main") == (
            "release: v1.0.1"
        )
        assert ship_repo.remote_tags() == {}
        assert ship_repo.local_tags() == {}

    def test_github_release_when_configured(self, ship_repo, fake_gh, monkeypatch):
        _configure(ship_repo, "  github_release: true\n")

        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        create = [c for c in fake_gh.calls if c[:2] == ["release", "create"]]
        assert len(create) == 1
        assert create[0][2] == "v1.0.1"
        assert "--verify-tag" in create[0]
        assert "--generate-notes" in create[0]
        assert fake_gh.releases == ["v1.0.1"]

    def test_no_release_by_default(self, ship_repo, fake_gh, monkeypatch):
        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert not [c for c in fake_gh.calls if c[0] == "release"]

    def test_failed_release_only_warns(self, ship_repo, fake_gh, monkeypatch):
        _configure(ship_repo, "  github_release: true\n")
        fake_gh.update(release_fails=True)

        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert "v1.0.1" in ship_repo.remote_tags()
        assert "GitHub release v1.0.1 not created" in result.output


class TestPullRequest:
    def _feature_branch(self, repo: ShipRepo) -> None:
        repo.git("checkout", "-q", "-b", "feat/thing")
        repo.other_commit("thing")

    def test_wait_tags_the_squash_commit_on_the_base(
        self, ship_repo, fake_gh, monkeypatch
    ):
        self._feature_branch(ship_repo)

        result = _ship(
            ship_repo,
            monkeypatch,
            "patch",
            "--pr",
            "--pr-base",
            "main",
            "--auto-merge",
            "--wait-deploy",
            "--no-deploy",
        )

        assert result.exit_code == 0, result.output
        squash = ship_repo.remote_head("main")
        local_release = ship_repo.git("rev-parse", "HEAD")
        assert squash != local_release
        assert ship_repo.git("log", "-1", "--format=%s", squash) == (
            "release: v1.0.1 (#7)"
        )
        assert ship_repo.remote_tags() == {"v1.0.1": squash}
        assert next(c[:4] for c in fake_gh.calls if c[:2] == ["pr", "merge"]) == [
            "pr",
            "merge",
            "--auto",
            "--squash",
        ]

    def test_wait_tags_a_merge_commit(self, ship_repo, fake_gh, monkeypatch):
        self._feature_branch(ship_repo)

        result = _ship(
            ship_repo,
            monkeypatch,
            "patch",
            "--pr",
            "--pr-base",
            "main",
            "--auto-merge",
            "--merge-method",
            "merge",
            "--wait-deploy",
            "--no-deploy",
        )

        assert result.exit_code == 0, result.output
        merge = ship_repo.remote_head("main")
        assert len(ship_repo.git("rev-list", "--parents", "-1", merge).split()) == 3
        assert ship_repo.remote_tags() == {"v1.0.1": merge}

    def test_without_wait_prints_the_tag_command(self, ship_repo, fake_gh, monkeypatch):
        self._feature_branch(ship_repo)

        result = _ship(
            ship_repo,
            monkeypatch,
            "patch",
            "--pr",
            "--pr-base",
            "main",
            "--auto-merge",
            "--no-deploy",
        )

        assert result.exit_code == 0, result.output
        assert "fraisier version tag --ref origin/main --push" in result.output
        assert ship_repo.remote_tags() == {}
        assert not [c for c in fake_gh.calls if c[:2] == ["pr", "view"]]

    def test_no_tag_skips_the_wait(self, ship_repo, fake_gh, monkeypatch):
        self._feature_branch(ship_repo)

        result = _ship(
            ship_repo,
            monkeypatch,
            "patch",
            "--pr",
            "--pr-base",
            "main",
            "--auto-merge",
            "--wait-deploy",
            "--no-deploy",
            "--no-tag",
        )

        assert result.exit_code == 0, result.output
        assert ship_repo.remote_tags() == {}
        assert not [c for c in fake_gh.calls if c[:2] == ["pr", "view"]]

    def test_unmerged_pr_only_warns(self, ship_repo, fake_gh, monkeypatch):
        self._feature_branch(ship_repo)
        fake_gh.update(merge="never")

        result = _ship(
            ship_repo,
            monkeypatch,
            "patch",
            "--pr",
            "--pr-base",
            "main",
            "--auto-merge",
            "--wait-deploy",
            "--no-deploy",
            "--merge-timeout",
            "0",
        )

        assert result.exit_code == 0, result.output
        assert "still open" in result.output
        assert "fraisier version tag --ref origin/main --push" in result.output
        assert ship_repo.remote_tags() == {}


class TestDryRun:
    def test_dry_run_names_the_tag(self, ship_repo, monkeypatch):
        result = _ship(ship_repo, monkeypatch, "patch", "--dry-run", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert "Tag: v<version> on the release commit" in result.output

    def test_dry_run_no_tag(self, ship_repo, monkeypatch):
        result = _ship(
            ship_repo, monkeypatch, "patch", "--dry-run", "--no-deploy", "--no-tag"
        )

        assert result.exit_code == 0, result.output
        assert "Tag: skip" in result.output


class TestReleaseBranchGuard:
    """Only a commit on ship.pr_base or origin's default branch is tagged."""

    def test_direct_ship_from_a_feature_branch_is_not_tagged(
        self, ship_repo, monkeypatch
    ):
        ship_repo.git("checkout", "-q", "-b", "feat/thing")
        ship_repo.other_commit("thing")

        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        pushed = ship_repo.git("rev-parse", "origin/feat/thing")
        assert ship_repo.git("log", "-1", "--format=%s", pushed) == "release: v1.0.1"
        assert ship_repo.remote_tags() == {}
        assert ship_repo.local_tags() == {}
        assert "not on origin/main" in result.output
        assert f"fraisier version tag --ref {pushed} --push" in result.output

    def test_direct_ship_on_ship_pr_base_is_tagged(self, ship_repo, monkeypatch):
        _configure(ship_repo, "  pr_base: dev\n")
        ship_repo.git("checkout", "-q", "-b", "dev")
        ship_repo.push("dev")
        ship_repo.git("branch", "-q", "--set-upstream-to=origin/dev")

        result = _ship(ship_repo, monkeypatch, "patch", "--no-deploy")

        assert result.exit_code == 0, result.output
        assert ship_repo.remote_tags() == {"v1.0.1": ship_repo.remote_head("dev")}

    def test_pr_merged_into_another_branch_is_not_tagged(
        self, ship_repo, fake_gh, monkeypatch
    ):
        ship_repo.git("branch", "-q", "staging")
        ship_repo.push("staging")
        ship_repo.git("checkout", "-q", "-b", "feat/thing")
        ship_repo.other_commit("thing")

        result = _ship(
            ship_repo,
            monkeypatch,
            "patch",
            "--pr",
            "--pr-base",
            "staging",
            "--auto-merge",
            "--wait-deploy",
            "--no-deploy",
        )

        assert result.exit_code == 0, result.output
        merged = ship_repo.remote_head("staging")
        assert ship_repo.remote_tags() == {}
        assert f"fraisier version tag --ref {merged} --push" in result.output


class TestAutoMergeCheck:
    def test_no_wait_when_auto_merge_is_not_enabled(
        self, ship_repo, fake_gh, monkeypatch
    ):
        ship_repo.git("checkout", "-q", "-b", "feat/thing")
        ship_repo.other_commit("thing")
        fake_gh.update(merge="refuse")

        started = time.monotonic()
        result = _ship(
            ship_repo,
            monkeypatch,
            "patch",
            "--pr",
            "--pr-base",
            "main",
            "--auto-merge",
            "--wait-deploy",
            "--no-deploy",
            # Bounds the test if the check regresses: it would poll for 30 s.
            "--merge-timeout",
            "30",
        )
        elapsed = time.monotonic() - started

        assert result.exit_code == 0, result.output
        assert elapsed < 20  # did not sit out the merge timeout
        assert len([c for c in fake_gh.calls if c[:2] == ["pr", "view"]]) == 1
        assert "auto-merge is not enabled" in result.output
        assert "fraisier version tag --ref origin/main --push" in result.output
        assert ship_repo.remote_tags() == {}
