"""A failed deploy rolls back to what *its own environment* last ran.

Every environment of a fraise shares one bare repository, and a deploy moves
that repository's HEAD. The previous deploy of production is therefore not the
bare repo's HEAD once staging has deployed since: rolling back there would put
the staging branch's code into production and call it a successful rollback.

These run the real ``APIDeployer.execute`` against real git and a real HTTP
health endpoint whose answer depends on the code the production worktree holds.
Only systemd is absent (no ``systemd_service``).
"""

from __future__ import annotations

import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

from fraisier.deployers.api import APIDeployer
from fraisier.deployers.base import DeploymentStatus
from fraisier.runners import LocalRunner

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _commit(work: Path, content: str) -> str:
    (work / "app.py").write_text(content)
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", content.strip())
    return _git(work, "rev-parse", "HEAD")


class _Repo:
    """An upstream work repository and the bare clone fraisier deploys from."""

    def __init__(self, root: Path) -> None:
        self.work = root / "upstream"
        self.work.mkdir()
        _git(self.work, "init", "-q", "--initial-branch", "main")
        _git(self.work, "config", "user.email", "test@fraisier.dev")
        _git(self.work, "config", "user.name", "Fraisier Test")
        self.bare = root / "app.git"

    def clone(self) -> None:
        _git(self.work.parent, "clone", "-q", "--bare", str(self.work), str(self.bare))
        _git(
            self.bare,
            "config",
            "remote.origin.fetch",
            "+refs/heads/*:refs/remotes/origin/*",
        )
        _git(self.bare, "fetch", "-q", "origin")

    def commit_on(self, branch: str, content: str) -> str:
        current = _git(self.work, "branch", "--show-current")
        if branch != current:
            exists = _git(self.work, "branch", "--list", branch)
            _git(self.work, "checkout", "-q", *([] if exists else ["-b"]), branch)
        sha = _commit(self.work, content)
        _git(self.work, "checkout", "-q", "main")
        return sha


@pytest.fixture
def health_url(tmp_path: Path) -> Iterator[str]:
    """A health endpoint that fails while production runs a BROKEN app.py."""
    app_file = tmp_path / "production" / "app.py"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            broken = app_file.exists() and "BROKEN" in app_file.read_text()
            self.send_response(503 if broken else 200)
            self.end_headers()
            self.wfile.write(b"no" if broken else b"ok")

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/health"
    finally:
        server.shutdown()
        server.server_close()


def _deployer(
    tmp_path: Path, repo: _Repo, environment: str, branch: str, health: str | None
) -> APIDeployer:
    config: dict[str, object] = {
        "fraise_name": "app",
        "environment": environment,
        "app_path": str(tmp_path / environment),
        "branch": branch,
        "repos_base": str(repo.bare.parent),
        "status_dir": str(tmp_path / "status"),
    }
    if health:
        config["health_check"] = {"url": health, "timeout": 5, "retries": 1}
    (tmp_path / environment).mkdir(exist_ok=True)
    deployer = APIDeployer(config, runner=LocalRunner())
    deployer.bare_repo = repo.bare
    return deployer


def test_production_rolls_back_to_its_own_last_deploy_not_staging(
    tmp_path: Path, health_url: str, test_db
):
    repo = _Repo(tmp_path)
    repo.commit_on("main", 'VERSION = "prod-v1"\n')
    repo.commit_on("staging", 'VERSION = "staging-only"\n')
    repo.clone()

    first = _deployer(tmp_path, repo, "production", "main", health_url).execute()
    assert first.success, first.error_message
    staged = _deployer(tmp_path, repo, "staging", "staging", None).execute()
    assert staged.success, staged.error_message

    repo.commit_on("main", 'VERSION = "BROKEN"\n')
    result = _deployer(tmp_path, repo, "production", "main", health_url).execute()

    production = (tmp_path / "production" / "app.py").read_text()
    assert "staging-only" not in production
    assert production == 'VERSION = "prod-v1"\n'
    assert result.status == DeploymentStatus.ROLLED_BACK


def test_a_failed_first_deploy_rolls_back_to_nothing(
    tmp_path: Path, health_url: str, test_db
):
    """The clone's default HEAD was never deployed here: not a rollback target."""
    repo = _Repo(tmp_path)
    repo.commit_on("main", 'VERSION = "never-deployed"\n')
    repo.commit_on("release", 'VERSION = "BROKEN"\n')
    repo.clone()

    result = _deployer(tmp_path, repo, "production", "release", health_url).execute()

    assert not result.success
    assert result.status != DeploymentStatus.ROLLED_BACK
    production = (tmp_path / "production" / "app.py").read_text()
    assert "never-deployed" not in production


def test_staging_deploys_do_not_move_productions_rollback_target(
    tmp_path: Path, health_url: str, test_db
):
    """Two production deploys with staging between: back to the second."""
    repo = _Repo(tmp_path)
    repo.commit_on("main", 'VERSION = "prod-v1"\n')
    repo.commit_on("staging", 'VERSION = "staging-1"\n')
    repo.clone()

    assert _deployer(tmp_path, repo, "production", "main", health_url).execute().success
    repo.commit_on("main", 'VERSION = "prod-v2"\n')
    assert _deployer(tmp_path, repo, "production", "main", health_url).execute().success
    assert _deployer(tmp_path, repo, "staging", "staging", None).execute().success

    repo.commit_on("main", 'VERSION = "BROKEN"\n')
    result = _deployer(tmp_path, repo, "production", "main", health_url).execute()

    assert result.status == DeploymentStatus.ROLLED_BACK
    assert (tmp_path / "production" / "app.py").read_text() == 'VERSION = "prod-v2"\n'
