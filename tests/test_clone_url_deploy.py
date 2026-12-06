"""A fraise configured with only ``clone_url`` deploys from a fresh clone.

Nothing prepares the bare repository by hand here: the deployer clones it
itself, as the documented ``clone_url`` setup does on a new host, then fetches
and checks out ``origin/<branch>``.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from fraisier.deployers.api import APIDeployer
from fraisier.runners import LocalRunner

if TYPE_CHECKING:
    from pathlib import Path


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _upstream(tmp_path: Path) -> Path:
    work = tmp_path / "upstream"
    work.mkdir()
    _git(work, "init", "-q", "--initial-branch", "main")
    _git(work, "config", "user.email", "test@fraisier.dev")
    _git(work, "config", "user.name", "Fraisier Test")
    (work / "app.py").write_text('VERSION = "main-1"\n')
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "main-1")
    _git(work, "checkout", "-q", "-b", "release")
    (work / "app.py").write_text('VERSION = "release-1"\n')
    _git(work, "commit", "-q", "-am", "release-1")
    _git(work, "checkout", "-q", "main")
    return work


def _deployer(tmp_path: Path, upstream: Path, branch: str) -> APIDeployer:
    app = tmp_path / f"app-{branch}"
    app.mkdir(exist_ok=True)
    return APIDeployer(
        {
            "fraise_name": "app",
            "environment": branch,
            "app_path": str(app),
            "branch": branch,
            "clone_url": f"file://{upstream}",
            "repos_base": str(tmp_path / "repos"),
            "status_dir": str(tmp_path / "status"),
        },
        runner=LocalRunner(),
    )


def test_a_first_deploy_clones_and_checks_out_the_branch(tmp_path, test_db):
    upstream = _upstream(tmp_path)

    result = _deployer(tmp_path, upstream, "main").execute()

    assert result.success, result.error_message
    assert (tmp_path / "app-main" / "app.py").read_text() == 'VERSION = "main-1"\n'


def test_a_branch_other_than_the_default_deploys(tmp_path, test_db):
    upstream = _upstream(tmp_path)

    result = _deployer(tmp_path, upstream, "release").execute()

    assert result.success, result.error_message
    assert (tmp_path / "app-release" / "app.py").read_text() == (
        'VERSION = "release-1"\n'
    )


def test_a_later_push_is_fetched_and_deployed(tmp_path, test_db):
    upstream = _upstream(tmp_path)
    assert _deployer(tmp_path, upstream, "main").execute().success

    (upstream / "app.py").write_text('VERSION = "main-2"\n')
    _git(upstream, "commit", "-q", "-am", "main-2")
    result = _deployer(tmp_path, upstream, "main").execute()

    assert result.success, result.error_message
    assert (tmp_path / "app-main" / "app.py").read_text() == 'VERSION = "main-2"\n'
