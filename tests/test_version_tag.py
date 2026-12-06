"""``fraisier version tag``: tag where each version landed, idempotently.

Real git against a temporary bare origin; ``gh`` is the recording fake from
``tests/fixtures/ship_repo.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from click.testing import CliRunner

from fraisier.cli import main
from fraisier.ship import tags as t

if TYPE_CHECKING:
    from tests.fixtures.ship_repo import ShipRepo


def _tag(repo: ShipRepo, monkeypatch, *args: str):
    monkeypatch.chdir(repo.work)
    return CliRunner().invoke(
        main,
        ["-c", str(repo.work / "fraises.yaml"), "version", "tag", *args],
        catch_exceptions=False,
    )


def _history(repo: ShipRepo) -> dict[str, str]:
    """1.0.0 (fixture) -> 1.0.1 -> 1.1.0 -> 1.1.1 with other commits between."""
    shas = {"1.0.0": repo.git("rev-parse", "HEAD")}
    repo.other_commit("a")
    shas["1.0.1"] = repo.set_version("1.0.1", "release: v1.0.1 (#2)")
    repo.other_commit("b")
    shas["1.1.0"] = repo.set_version("1.1.0", "release: v1.1.0 (#3)")
    shas["1.1.1"] = repo.set_version("1.1.1", "release: v1.1.1 (#4)")
    repo.other_commit("c")
    repo.push()
    return shas


class TestVersionChanges:
    def test_lists_first_parent_version_changes(self, ship_repo):
        shas = _history(ship_repo)

        changes = t.version_changes(ship_repo.work, "origin/main", "pyproject.toml")

        assert [(c.version, c.sha) for c in changes] == list(shas.items())

    def test_ignores_a_side_branch_and_tags_its_merge(self, ship_repo):
        ship_repo.git("checkout", "-q", "-b", "side")
        side_bump = ship_repo.set_version("2.0.0")
        ship_repo.git("checkout", "-q", "main")
        ship_repo.other_commit("main-work")
        ship_repo.git("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        merge = ship_repo.git("rev-parse", "HEAD")

        changes = t.version_changes(ship_repo.work, "HEAD", "pyproject.toml")

        assert [(c.version, c.sha) for c in changes][-1] == ("2.0.0", merge)
        assert side_bump not in {c.sha for c in changes}

    def test_pyproject_in_a_subdirectory(self, ship_repo):
        sub = ship_repo.work / "backend"
        sub.mkdir()
        (sub / "pyproject.toml").write_text('[project]\nversion = "3.0.0"\n')
        ship_repo.git("add", "backend")
        ship_repo.git("commit", "-q", "-m", "add backend")

        repo, rel = t.locate_pyproject(sub / "pyproject.toml")

        assert rel == "backend/pyproject.toml"
        assert repo == ship_repo.work.resolve()
        assert [c.version for c in t.version_changes(repo, "HEAD", rel)] == ["3.0.0"]


class TestCurrentVersion:
    def test_tags_the_commit_where_the_version_landed(self, ship_repo, monkeypatch):
        shas = _history(ship_repo)

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main")

        assert result.exit_code == 0, result.output
        assert ship_repo.local_tags() == {"v1.1.1": shas["1.1.1"]}
        assert ship_repo.remote_tags() == {}
        assert "push them with --push" in result.output

    def test_default_ref_is_origin_of_ship_pr_base(self, ship_repo, monkeypatch):
        (ship_repo.work / "fraises.yaml").write_text(
            "fraises: {}\nship:\n  pr_base: dev\n  checks: []\n"
        )
        ship_repo.git("commit", "-q", "-am", "config")
        ship_repo.push()
        ship_repo.git("checkout", "-q", "-b", "dev")
        dev_bump = ship_repo.set_version("1.2.0")
        ship_repo.push("dev")
        ship_repo.git("checkout", "-q", "main")

        result = _tag(ship_repo, monkeypatch, "--dry-run")

        assert result.exit_code == 0, result.output
        assert f"Would tag v1.2.0 at {dev_bump[:12]}" in result.output

    def test_already_tagged_is_a_no_op(self, ship_repo, monkeypatch):
        _history(ship_repo)
        ship_repo.git("tag", "v1.1.1", "origin/main~1")
        before = ship_repo.local_tags()

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--push")

        assert result.exit_code == 0, result.output
        assert "is tagged" in result.output
        assert ship_repo.local_tags() == before
        assert ship_repo.remote_tags() == {}

    def test_dry_run_creates_nothing(self, ship_repo, monkeypatch):
        shas = _history(ship_repo)

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--dry-run")

        assert result.exit_code == 0, result.output
        assert f"Would tag v1.1.1 at {shas['1.1.1'][:12]}" in result.output
        assert ship_repo.local_tags() == {}

    def test_fetches_the_ref_first(self, ship_repo, monkeypatch, tmp_path):
        other = tmp_path / "other"
        ship_repo.git("clone", "-q", str(ship_repo.remote), str(other))
        (other / "pyproject.toml").write_text('[project]\nversion = "1.0.9"\n')
        ship_repo.git("commit", "-q", "-am", "release: v1.0.9", cwd=other)
        ship_repo.git("push", "-q", "origin", "main", cwd=other)
        landed = ship_repo.git("rev-parse", "HEAD", cwd=other)

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--push")

        assert result.exit_code == 0, result.output
        assert ship_repo.remote_tags() == {"v1.0.9": landed}


class TestBackfill:
    def test_tags_every_missing_version(self, ship_repo, monkeypatch):
        shas = _history(ship_repo)

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--backfill")

        assert result.exit_code == 0, result.output
        assert ship_repo.local_tags() == {f"v{v}": s for v, s in shas.items()}
        assert "4 tag(s) to create, 0 version(s) already tagged" in result.output

    def test_skips_tagged_versions_and_never_moves_a_tag(self, ship_repo, monkeypatch):
        shas = _history(ship_repo)
        # v1.0.1 sits on the wrong commit, locally; v1.1.0 exists only on origin.
        ship_repo.git("tag", "-a", "-m", "odd", "v1.0.1", shas["1.0.0"])
        ship_repo.git("tag", "v1.1.0", shas["1.1.0"])
        ship_repo.git("push", "-q", "origin", "v1.1.0")
        ship_repo.git("tag", "-d", "v1.1.0")

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--backfill")

        assert result.exit_code == 0, result.output
        assert ship_repo.local_tags() == {
            "v1.0.0": shas["1.0.0"],
            "v1.0.1": shas["1.0.0"],  # untouched
            "v1.1.1": shas["1.1.1"],
        }
        assert "2 tag(s) to create, 2 version(s) already tagged" in result.output

    def test_duplicate_version_tags_the_first_and_warns(self, ship_repo, monkeypatch):
        first = ship_repo.set_version("1.0.1")
        ship_repo.set_version("1.0.2")
        second = ship_repo.set_version("1.0.1", "Revert release: v1.0.2")
        ship_repo.push()

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--backfill")

        assert result.exit_code == 0, result.output
        assert ship_repo.local_tags()["v1.0.1"] == first
        assert "v1.0.1 lands 2 times" in result.output
        assert second[:12] in result.output

    def test_push_pushes_only_the_new_tags(self, ship_repo, monkeypatch):
        shas = _history(ship_repo)
        ship_repo.git("tag", "v1.0.0", shas["1.0.0"])
        ship_repo.git("push", "-q", "origin", "v1.0.0")
        ship_repo.git("tag", "scratch-local", shas["1.0.1"])

        calls: list[list[str]] = []
        real_push = t.push_tags

        def spy(repo, versions, **kw):
            calls.append(list(versions))
            return real_push(repo, versions, **kw)

        monkeypatch.setattr(t, "push_tags", spy)
        result = _tag(
            ship_repo, monkeypatch, "--ref", "origin/main", "--backfill", "--push"
        )

        assert result.exit_code == 0, result.output
        assert calls == [["1.0.1", "1.1.0", "1.1.1"]]  # one push, new tags only
        assert set(ship_repo.remote_tags()) == {"v1.0.0", "v1.0.1", "v1.1.0", "v1.1.1"}

    def test_dry_run_lists_and_creates_nothing(self, ship_repo, monkeypatch):
        _history(ship_repo)

        result = _tag(
            ship_repo,
            monkeypatch,
            "--ref",
            "origin/main",
            "--backfill",
            "--push",
            "--release",
            "--dry-run",
        )

        assert result.exit_code == 0, result.output
        assert result.output.count("Would tag v") == 4
        assert "Would push 4 tag(s)" in result.output
        assert ship_repo.local_tags() == {}
        assert ship_repo.remote_tags() == {}


class TestRelease:
    def test_release_uses_verify_tag_and_skips_existing(
        self, ship_repo, fake_gh, monkeypatch
    ):
        _history(ship_repo)
        fake_gh.update(releases=["v1.1.0"])

        result = _tag(
            ship_repo,
            monkeypatch,
            "--ref",
            "origin/main",
            "--backfill",
            "--push",
            "--release",
        )

        assert result.exit_code == 0, result.output
        creates = [c for c in fake_gh.calls if c[:2] == ["release", "create"]]
        assert [c[2] for c in creates] == ["v1.0.0", "v1.0.1", "v1.1.1"]
        assert all("--verify-tag" in c and "--generate-notes" in c for c in creates)
        # Notes start at the previous tag.
        v111 = creates[-1]
        assert v111[v111.index("--notes-start-tag") + 1] == "v1.1.0"
        assert "release v1.1.0 already exists" in result.output

    def test_release_of_an_existing_tag(self, ship_repo, fake_gh, monkeypatch):
        shas = _history(ship_repo)
        ship_repo.git("tag", "v1.1.1", shas["1.1.1"])
        ship_repo.git("push", "-q", "origin", "v1.1.1")

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--release")

        assert result.exit_code == 0, result.output
        assert fake_gh.releases == ["v1.1.1"]

    def test_release_without_push_does_not_release_new_tags(
        self, ship_repo, fake_gh, monkeypatch
    ):
        _history(ship_repo)

        result = _tag(ship_repo, monkeypatch, "--ref", "origin/main", "--release")

        assert result.exit_code == 0, result.output
        assert fake_gh.releases == []
        assert "pass --push" in result.output

    def test_release_failure_is_reported(self, ship_repo, fake_gh, monkeypatch):
        _history(ship_repo)
        fake_gh.update(release_fails=True)

        result = _tag(
            ship_repo, monkeypatch, "--ref", "origin/main", "--push", "--release"
        )

        assert result.exit_code == 1
        assert "v1.1.1" in ship_repo.remote_tags()
        assert "HTTP 422" in result.output


class TestReleaseBranchGuard:
    def _feature_release(self, repo: ShipRepo) -> str:
        repo.git("checkout", "-q", "-b", "feat/thing")
        sha = repo.set_version("1.0.1")
        repo.git("push", "-q", "-u", "origin", "feat/thing")
        return sha

    def test_default_ref_on_a_feature_branch_tags_nothing(self, ship_repo, monkeypatch):
        sha = self._feature_release(ship_repo)

        result = _tag(ship_repo, monkeypatch, "--push")

        assert result.exit_code == 0, result.output
        assert ship_repo.local_tags() == {}
        assert ship_repo.remote_tags() == {}
        assert "not on origin/main" in result.output
        assert f"fraisier version tag --ref {sha} --push" in result.output

    def test_explicit_ref_overrides_the_guard(self, ship_repo, monkeypatch):
        sha = self._feature_release(ship_repo)

        result = _tag(ship_repo, monkeypatch, "--ref", sha, "--push")

        assert result.exit_code == 0, result.output
        assert ship_repo.remote_tags() == {"v1.0.1": sha}

    def test_default_ref_on_the_default_branch_is_tagged(self, ship_repo, monkeypatch):
        sha = ship_repo.set_version("1.0.1")
        ship_repo.push()

        result = _tag(ship_repo, monkeypatch)

        assert result.exit_code == 0, result.output
        assert ship_repo.local_tags() == {"v1.0.1": sha}
