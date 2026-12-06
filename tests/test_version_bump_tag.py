"""``fraisier version bump`` cannot tag (it does not commit); it says how."""

from __future__ import annotations

from click.testing import CliRunner

from fraisier.cli import main


class TestVersionBump:
    def _bump(self, ship_repo, monkeypatch, *args):
        monkeypatch.chdir(ship_repo.work)
        return CliRunner().invoke(main, ["version", "bump", "patch", *args])

    def test_bump_says_how_to_tag(self, ship_repo, monkeypatch):
        result = self._bump(ship_repo, monkeypatch)

        assert result.exit_code == 0, result.output
        assert "fraisier version tag --push" in result.output
        assert ship_repo.local_tags() == {}

    def test_no_tag_drops_the_tag_step(self, ship_repo, monkeypatch):
        result = self._bump(ship_repo, monkeypatch, "--no-tag")

        assert result.exit_code == 0, result.output
        assert "version tag" not in result.output
