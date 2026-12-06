"""Real git repositories and a fake ``gh`` for release-tagging tests.

``ShipRepo`` is a working clone of a temporary bare ``origin``: tags and
pushes go to that bare repository, never anywhere else. The fake ``gh`` on
PATH records every call and answers from a small JSON state file:

- ``pr create`` prints a PR URL;
- ``pr merge --auto --<method>`` enables auto-merge and merges (unless the
  state says ``"merge": "never"``: enabled, never merges; or ``"refuse"``:
  gh fails and auto-merge stays off) the pushed branch on ``origin`` the
  way GitHub would (a squash commit, a merge commit, or a rebase) from a
  separate clone, so the commit that lands on the base is not the local one;
- ``pr view --json ...`` reports the PR as MERGED with that commit;
- ``release view`` / ``release create`` read and add to a release list.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

_FAKE_GH = r"""
import json, os, subprocess, sys

state_path = os.environ["FAKE_GH_STATE"]
with open(state_path) as f:
    state = json.load(f)
args = sys.argv[1:]
state["calls"].append(args)


def save():
    with open(state_path, "w") as f:
        json.dump(state, f)


def git(*a, cwd):
    return subprocess.run(
        ["git", *a], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


url = "https://github.example/acme/app/pull/7"
if args[:2] == ["pr", "create"]:
    state["pr"] = {
        "base": args[args.index("--base") + 1],
        "title": args[args.index("--title") + 1],
        "head": git("rev-parse", "--abbrev-ref", "HEAD", cwd=os.getcwd()),
    }
    save()
    print(url)
elif args[:2] == ["pr", "merge"]:
    pr = state["pr"]
    if state.get("merge") == "refuse":
        print("auto-merge is not allowed for this repository", file=sys.stderr)
        save()
        sys.exit(1)
    pr["auto_merge"] = True
    if state.get("merge") == "never":
        save()
        sys.exit(0)
    method = next(a[2:] for a in args if a in ("--squash", "--merge", "--rebase"))
    merger = state["merger"]
    git("fetch", "-q", "origin", cwd=merger)
    git("checkout", "-q", "-B", pr["base"], "origin/" + pr["base"], cwd=merger)
    title = pr["title"] + " (#7)"
    if method == "squash":
        git("merge", "-q", "--squash", "origin/" + pr["head"], cwd=merger)
        git("commit", "-q", "-m", title, cwd=merger)
    elif method == "merge":
        git("merge", "-q", "--no-ff", "-m", title, "origin/" + pr["head"], cwd=merger)
    else:
        git("rebase", "-q", "origin/" + pr["base"], "origin/" + pr["head"], cwd=merger)
        git("checkout", "-q", "-B", pr["base"], cwd=merger)
    git("push", "-q", "origin", pr["base"], cwd=merger)
    pr["merge_commit"] = git("rev-parse", "HEAD", cwd=merger)
    save()
elif args[:2] == ["pr", "view"]:
    pr = state.get("pr")
    if not pr:
        print("no pull requests found", file=sys.stderr)
        save()
        sys.exit(1)
    merged = "merge_commit" in pr
    print(json.dumps({
        "state": "MERGED" if merged else "OPEN",
        "mergeCommit": {"oid": pr["merge_commit"]} if merged else None,
        "autoMergeRequest": (
            {"mergeMethod": "SQUASH"} if pr.get("auto_merge") and not merged else None
        ),
        "baseRefName": pr["base"],
    }))
    save()
elif args[:2] == ["release", "view"]:
    save()
    sys.exit(0 if args[2] in state["releases"] else 1)
elif args[:2] == ["release", "create"]:
    if state.get("release_fails"):
        print("HTTP 422: Validation Failed", file=sys.stderr)
        save()
        sys.exit(1)
    state["releases"].append(args[2])
    save()
else:
    save()
    print("fake gh: unhandled " + " ".join(args), file=sys.stderr)
    sys.exit(2)
"""


@dataclass
class FakeGh:
    """Handle on the fake ``gh``: its recorded calls and its state."""

    state_path: Path

    def state(self) -> dict:
        return json.loads(self.state_path.read_text())

    def update(self, **values: object) -> None:
        state = self.state()
        state.update(values)
        self.state_path.write_text(json.dumps(state))

    @property
    def calls(self) -> list[list[str]]:
        return self.state()["calls"]

    @property
    def releases(self) -> list[str]:
        return self.state()["releases"]


@dataclass
class ShipRepo:
    """A working clone (``work``) of a bare ``origin`` (``remote``)."""

    work: Path
    remote: Path

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=cwd or self.work,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def set_version(self, version: str, message: str | None = None) -> str:
        """Commit pyproject.toml at *version*; return the commit SHA."""
        (self.work / "pyproject.toml").write_text(
            f'[project]\nname = "app"\nversion = "{version}"\n'
        )
        self.git("add", "pyproject.toml")
        self.git("commit", "-q", "-m", message or f"release: v{version}")
        return self.git("rev-parse", "HEAD")

    def other_commit(self, name: str) -> str:
        """Commit a change that leaves the version alone."""
        (self.work / f"{name}.txt").write_text(name)
        self.git("add", f"{name}.txt")
        self.git("commit", "-q", "-m", f"feat: {name}")
        return self.git("rev-parse", "HEAD")

    def push(self, branch: str = "main") -> None:
        self.git("push", "-q", "origin", branch)

    def local_tags(self) -> dict[str, str]:
        """``{tag: commit it points to}`` in the working clone."""
        return self._tags(self.work)

    def remote_tags(self) -> dict[str, str]:
        """``{tag: commit it points to}`` on origin."""
        return self._tags(self.remote)

    def _tags(self, repo: Path) -> dict[str, str]:
        out = self.git(
            "for-each-ref",
            "--format=%(refname:short) %(*objectname) %(objectname)",
            "refs/tags",
            cwd=repo,
        )
        tags = {}
        for line in out.splitlines():
            name, *shas = line.split()
            tags[name] = shas[0]  # peeled commit for annotated, else the commit
        return tags

    def remote_head(self, branch: str = "main") -> str:
        return self.git("rev-parse", branch, cwd=self.remote)


@pytest.fixture
def git_identity(tmp_path_factory, monkeypatch):
    """A neutral git identity and no user/system git config (no signing)."""
    home = tmp_path_factory.mktemp("gitconfig")
    empty = home / "gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for kind in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{kind}_NAME", "Fraisier Test")
        monkeypatch.setenv(f"GIT_{kind}_EMAIL", "test@fraisier.dev")


@pytest.fixture
def ship_repo(tmp_path, git_identity) -> ShipRepo:
    """A repository at v1.0.0 on ``main``, pushed to a bare origin."""
    remote = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True
    )
    work = tmp_path / "work"
    subprocess.run(
        ["git", "clone", "-q", str(remote), str(work)],
        check=True,
        capture_output=True,
    )
    repo = ShipRepo(work=work, remote=remote)
    repo.git("checkout", "-q", "-B", "main")
    (work / "fraises.yaml").write_text("fraises: {}\nship:\n  checks: []\n")
    repo.git("add", "fraises.yaml")
    repo.set_version("1.0.0", "chore: initial")
    repo.push()
    repo.git("branch", "-q", "--set-upstream-to=origin/main")
    return repo


@pytest.fixture
def fake_gh(tmp_path, monkeypatch, ship_repo) -> FakeGh:
    """Put a recording fake ``gh`` first on PATH."""
    bindir = tmp_path / "fake-bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(f"#!{sys.executable}\n" + textwrap.dedent(_FAKE_GH))
    gh.chmod(0o755)
    merger = tmp_path / "merger"
    subprocess.run(
        ["git", "clone", "-q", str(ship_repo.remote), str(merger)],
        check=True,
        capture_output=True,
    )
    state_path = tmp_path / "fake-gh.json"
    state_path.write_text(
        json.dumps({"calls": [], "releases": [], "merger": str(merger)})
    )
    monkeypatch.setenv("FAKE_GH_STATE", str(state_path))
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return FakeGh(state_path=state_path)
