"""Tests for fraisier ship command."""

import contextlib
import subprocess
from unittest.mock import MagicMock, patch

import yaml
from click.testing import CliRunner

from fraisier.cli import main


def _setup_project(tmp_path, version="1.0.0", webhook_secret=None):
    """Create pyproject.toml and fraises.yaml."""
    pp = tmp_path / "pyproject.toml"
    pp.write_text(f'[project]\nname = "myapp"\nversion = "{version}"\n')

    config: dict[str, object] = {
        "fraises": {
            "my_api": {
                "type": "api",
                "environments": {
                    "production": {
                        "name": "my-api",
                        "app_path": "/var/www/my-api",
                    },
                },
            },
        },
    }
    if webhook_secret:
        config["git"] = {
            "provider": "github",
            "github": {"webhook_secret": webhook_secret},
        }

    cfg = tmp_path / "fraises.yaml"
    cfg.write_text(yaml.dump(config))
    return str(cfg)


class TestShipCommand:
    """Test fraisier ship bumps, commits, and pushes."""

    @patch("subprocess.run")
    def test_ship_patch_bumps_version(self, mock_run, tmp_path):
        """Test ship patch bumps version from 1.0.0 to 1.0.1."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "1.0.1" in result.output

    @patch("subprocess.run")
    def test_ship_creates_git_commit(self, mock_run, tmp_path):
        """Test ship creates a git commit with version message."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )

        # Should have called git add --update and git commit
        calls = mock_run.call_args_list
        commands = [c[0][0] for c in calls]
        assert any(cmd == ["git", "add", "--update"] for cmd in commands)
        assert any("git" in str(cmd) and "commit" in str(cmd) for cmd in commands)

    @patch("subprocess.run")
    def test_ship_pushes_to_remote(self, mock_run, tmp_path):
        """Test ship pushes to git remote."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )

        calls = mock_run.call_args_list
        commands = [c[0][0] for c in calls]
        assert any("git" in str(cmd) and "push" in str(cmd) for cmd in commands)


def _setup_project_with_pipeline(tmp_path, version="1.0.0"):
    """Create project with ship pipeline config."""
    pp = tmp_path / "pyproject.toml"
    pp.write_text(f'[project]\nname = "myapp"\nversion = "{version}"\n')

    config = {
        "fraises": {
            "my_api": {
                "type": "api",
                "environments": {
                    "production": {
                        "name": "my-api",
                        "app_path": "/var/www/my-api",
                    },
                },
            },
        },
        "ship": {
            "pr_base": "dev",
            "checks": [
                {
                    "name": "ruff-fix",
                    "command": ["echo", "ruff"],
                    "phase": "fix",
                },
                {
                    "name": "pytest",
                    "command": ["echo", "tests"],
                    "phase": "test",
                    "timeout": 120,
                },
            ],
        },
    }

    cfg = tmp_path / "fraises.yaml"
    cfg.write_text(yaml.dump(config))
    return str(cfg)


class TestShipPipelineIntegration:
    """Test ship with pipeline config."""

    @patch("subprocess.run")
    @patch("fraisier.ship.pipeline.run_check")
    def test_ship_uses_no_verify_with_pipeline(self, mock_check, mock_run, tmp_path):
        """Pipeline path uses --no-verify on commit."""
        mock_run.return_value = MagicMock(returncode=0)
        from fraisier.ship.checks import CheckResult

        mock_check.return_value = CheckResult(
            name="test", success=True, output="", duration_seconds=0.1
        )
        cfg = _setup_project_with_pipeline(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        calls = mock_run.call_args_list
        commit_calls = [c[0][0] for c in calls if "commit" in str(c[0][0])]
        assert any("--no-verify" in cmd for cmd in commit_calls)

    @patch("subprocess.run")
    @patch("fraisier.ship.pipeline.run_check")
    def test_ship_no_pipeline_uses_no_verify(self, mock_check, mock_run, tmp_path):
        """A project without ship: config still ships via the pipeline path
        (empty pipeline, --no-verify commit)."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        calls = mock_run.call_args_list
        commit_calls = [c[0][0] for c in calls if "commit" in str(c[0][0])]
        assert any("--no-verify" in cmd for cmd in commit_calls)
        mock_check.assert_not_called()

    @patch("subprocess.run")
    @patch("fraisier.ship.pipeline.run_check")
    def test_ship_fix_failure_aborts(self, mock_check, mock_run, tmp_path):
        """Fix phase failure aborts ship."""
        mock_run.return_value = MagicMock(returncode=0)
        from fraisier.ship.checks import CheckResult

        mock_check.return_value = CheckResult(
            name="ruff-fix",
            success=False,
            output="lint error",
            duration_seconds=0.1,
        )
        cfg = _setup_project_with_pipeline(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code != 0
        assert "Fix checks failed" in result.output

    @patch("subprocess.run")
    @patch("fraisier.ship.pipeline.run_check")
    def test_ship_check_failure_leaves_version_unbumped(
        self, mock_check, mock_run, tmp_path
    ):
        """A failing check leaves pyproject.toml unbumped (issue #253).

        The on-disk bump is deferred until *after* the check phases pass, so
        an aborted ship leaves a clean working tree — no stray bump to revert,
        and a retry bumps from the original version rather than the bumped one.
        """
        mock_run.return_value = MagicMock(returncode=0)
        from fraisier.ship.checks import CheckResult

        # Fix phase passes; the verify (test) phase fails — the latest point a
        # check can fail, proving the bump is deferred past the whole pipeline.
        def _check(check, _cwd):
            return CheckResult(
                name=check.name,
                success=check.phase == "fix",
                output="" if check.phase == "fix" else "boom",
                duration_seconds=0.1,
            )

        mock_check.side_effect = _check
        cfg = _setup_project_with_pipeline(tmp_path, version="1.0.0")
        pp = tmp_path / "pyproject.toml"

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(pp),
            ],
        )

        assert result.exit_code != 0
        assert "Validation/test checks failed" in result.output
        # Working tree must be clean: version is still 1.0.0, not bumped to 1.0.1.
        assert 'version = "1.0.0"' in pp.read_text()
        assert "1.0.1" not in pp.read_text()

    @patch("subprocess.run")
    @patch("fraisier.ship.pr.create_pr")
    @patch("fraisier.ship.pipeline.run_check")
    def test_ship_pr_flag_creates_pr(
        self, mock_check, mock_create_pr, mock_run, tmp_path
    ):
        """--pr creates a PR after push."""
        mock_run.return_value = MagicMock(returncode=0)
        from fraisier.ship.checks import CheckResult

        mock_check.return_value = CheckResult(
            name="test", success=True, output="", duration_seconds=0.1
        )
        mock_create_pr.return_value = "https://github.com/test/pr/1"
        cfg = _setup_project_with_pipeline(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pr",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        mock_create_pr.assert_called_once()

    def test_dry_run_shows_pipeline_checks(self, tmp_path):
        """--dry-run lists pipeline checks."""
        cfg = _setup_project_with_pipeline(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "Pipeline checks" in result.output
        assert "ruff-fix" in result.output
        assert "pytest" in result.output


class TestShipDryRun:
    """Test fraisier ship --dry-run."""

    def test_dry_run_shows_plan(self, tmp_path):
        """Test --dry-run shows what would happen without executing."""
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "1.0.1" in result.output
        assert "dry" in result.output.lower()

    def test_dry_run_does_not_modify_files(self, tmp_path):
        """Test --dry-run leaves version files unchanged."""
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )

        # pyproject.toml should still be 1.0.0
        assert 'version = "1.0.0"' in (tmp_path / "pyproject.toml").read_text()

    @patch("subprocess.run")
    def test_dry_run_does_not_call_git(self, mock_run, tmp_path):
        """Test --dry-run does not invoke any git commands."""
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        calls = [c[0][0] for c in mock_run.call_args_list if c[0]]
        destructive = {"git add", "git commit", "git push"}
        assert not any(
            " ".join(cmd[:2]) in destructive for cmd in calls if isinstance(cmd, list)
        ), f"dry-run must not invoke destructive git commands, got: {calls}"


class TestShipBumpTypes:
    """Test all bump types work."""

    @patch("subprocess.run")
    def test_ship_minor(self, mock_run, tmp_path):
        """Test ship minor bumps 1.0.0 -> 1.1.0."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "minor",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert "1.1.0" in result.output

    @patch("subprocess.run")
    def test_ship_major(self, mock_run, tmp_path):
        """Test ship major bumps 1.0.0 -> 2.0.0."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "major",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert "2.0.0" in result.output


class TestShipNoBump:
    """Test fraisier ship --no-bump."""

    @patch("subprocess.run")
    def test_ship_no_bump_skips_version_change(self, mock_run, tmp_path):
        """--no-bump leaves pyproject.toml unchanged."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path, version="1.2.3")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "--no-bump",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0

        # pyproject.toml should still be 1.2.3
        assert 'version = "1.2.3"' in (tmp_path / "pyproject.toml").read_text()

    @patch("subprocess.run")
    def test_ship_no_bump_commits_with_current_version(self, mock_run, tmp_path):
        """--no-bump commits with the current version in the message."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path, version="2.0.0")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "--no-bump",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0

        calls = mock_run.call_args_list
        commit_calls = [c for c in calls if "commit" in str(c[0][0])]
        assert len(commit_calls) >= 1
        commit_msg = str(commit_calls[0])
        assert "v2.0.0" in commit_msg

    @patch("subprocess.run")
    def test_ship_no_bump_still_pushes(self, mock_run, tmp_path):
        """--no-bump still stages, commits, and pushes."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "--no-bump",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        calls = mock_run.call_args_list
        commands = [c[0][0] for c in calls]
        assert any(cmd == ["git", "add", "--update"] for cmd in commands)
        assert any("push" in str(cmd) for cmd in commands)

    def test_ship_no_bump_dry_run(self, tmp_path):
        """--no-bump --dry-run shows plan without version bump."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "--no-bump",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "no bump" in result.output.lower() or "1.0.0" in result.output

    def test_ship_bump_type_required_without_no_bump(self, tmp_path):
        """bump_type is required when --no-bump is not set."""
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "--no-deploy",
            ],
        )
        assert result.exit_code != 0

    def test_ship_no_bump_with_bump_type_is_error(self, tmp_path):
        """Passing both --no-bump and a bump type is an error."""
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-bump",
                "--no-deploy",
            ],
        )
        assert result.exit_code != 0


class TestShipGitPush:
    """Test git push with upstream detection (#45)."""

    @patch("subprocess.run")
    def test_push_uses_set_upstream_when_no_tracking(self, mock_run, tmp_path):
        """Push uses -u origin HEAD when branch has no upstream."""
        cfg = _setup_project(tmp_path)

        def side_effect(cmd, **kwargs):
            # Simulate no upstream: rev-parse @{u} fails
            if "@{u}" in str(cmd):
                return MagicMock(returncode=128, stdout="", stderr="no upstream")
            return MagicMock(returncode=0, stdout="main\n", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0

        calls = mock_run.call_args_list
        push_calls = [c[0][0] for c in calls if "push" in str(c[0][0])]
        assert any(cmd == ["git", "push", "-u", "origin", "HEAD"] for cmd in push_calls)

    @patch("subprocess.run")
    def test_push_uses_plain_push_when_upstream_exists(self, mock_run, tmp_path):
        """Push uses plain git push when upstream is already set."""
        cfg = _setup_project(tmp_path)

        def side_effect(cmd, **kwargs):
            # Simulate upstream exists: rev-parse @{u} succeeds
            if "@{u}" in str(cmd):
                return MagicMock(returncode=0, stdout="origin/main\n", stderr="")
            return MagicMock(returncode=0, stdout="main\n", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0

        calls = mock_run.call_args_list
        push_calls = [c[0][0] for c in calls if "push" in str(c[0][0])]
        assert any(cmd == ["git", "push"] for cmd in push_calls)
        assert not any("-u" in str(cmd) for cmd in push_calls)


class TestShipDeploy:
    """Test ship triggers deploy after push."""

    @patch("subprocess.run")
    def test_ship_no_deploy_skips_deploy(self, mock_run, tmp_path):
        """ship --no-deploy does not trigger deployment."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "Shipped" in result.output
        # No deploy output
        assert "Deploying" not in result.output

    @patch("subprocess.run")
    def test_ship_triggers_deploy_for_mapped_branch(self, mock_run, tmp_path):
        """ship triggers deploy when branch has a mapped fraise."""
        mock_run.return_value = MagicMock(returncode=0, stdout="main\n", stderr="")
        cfg_data = {
            "fraises": {
                "my_api": {
                    "type": "api",
                    "environments": {
                        "production": {
                            "name": "my-api",
                            "app_path": "/var/www/api",
                        },
                    },
                },
            },
            "branch_mapping": {
                "main": {
                    "fraise": "my_api",
                    "environment": "production",
                },
            },
        }
        cfg_file = tmp_path / "fraises.yaml"
        cfg_file.write_text(yaml.dump(cfg_data))
        _setup_project(tmp_path)

        from fraisier.deployers.base import DeploymentResult, DeploymentStatus

        mock_deployer = MagicMock()
        mock_deployer.is_deployment_needed.return_value = True
        mock_deployer.execute.return_value = DeploymentResult(
            success=True,
            status=DeploymentStatus.SUCCESS,
            old_version="v1",
            new_version="v2",
            duration_seconds=1.0,
        )

        runner = CliRunner()
        with (
            patch("fraisier.config.get_config") as mock_gc,
            patch(
                "fraisier.cli._helpers._get_deployer",
                return_value=mock_deployer,
            ),
            patch("fraisier.locking.deployment_lock"),
        ):
            mock_cfg = MagicMock()
            mock_cfg.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                    "app_path": "/var/www/api",
                }
            ]
            mock_gc.return_value = mock_cfg

            result = runner.invoke(
                main,
                [
                    "-c",
                    str(cfg_file),
                    "ship",
                    "patch",
                    "--pyproject",
                    str(tmp_path / "pyproject.toml"),
                ],
            )

        assert result.exit_code == 0
        mock_deployer.execute.assert_called_once()

    @patch("subprocess.run")
    def test_ship_dry_run_shows_deploy_info(self, mock_run, tmp_path):
        """ship --dry-run mentions deploy in plan."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "Deploy" in result.output

    @patch("subprocess.run")
    def test_ship_dry_run_shows_skip_when_bare_repo_missing(self, mock_run, tmp_path):
        """ship --dry-run shows accurate skip note when bare repo is absent."""
        from fraisier.deployers.api import APIDeployer

        mock_run.return_value = MagicMock(returncode=0, stdout="main\n", stderr="")
        cfg_data = {
            "fraises": {
                "my_api": {
                    "type": "api",
                    "environments": {
                        "production": {
                            "name": "my-api",
                            "app_path": "/var/www/api",
                            "git_repo": str(tmp_path / "nonexistent.git"),
                        },
                    },
                },
            },
            "branch_mapping": {
                "main": {"fraise": "my_api", "environment": "production"},
            },
        }
        cfg_file = tmp_path / "fraises.yaml"
        cfg_file.write_text(yaml.dump(cfg_data))
        _setup_project(tmp_path)

        mock_deployer = MagicMock(spec=APIDeployer)
        mock_deployer.bare_repo = tmp_path / "nonexistent.git"

        runner = CliRunner()
        with (
            patch("fraisier.config.get_config") as mock_gc,
            patch("fraisier.cli._helpers._get_deployer", return_value=mock_deployer),
        ):
            mock_cfg = MagicMock()
            mock_cfg.get_fraise_for_branch.return_value = {
                "fraise_name": "my_api",
                "environment": "production",
                "type": "api",
                "git_repo": str(tmp_path / "nonexistent.git"),
            }
            mock_gc.return_value = mock_cfg

            result = runner.invoke(
                main,
                [
                    "-c",
                    str(cfg_file),
                    "ship",
                    "patch",
                    "--dry-run",
                    "--pyproject",
                    str(tmp_path / "pyproject.toml"),
                ],
            )

        assert result.exit_code == 0
        assert "skip" in result.output.lower()
        assert "webhook" in result.output
        assert "trigger for branch-mapped fraises" not in result.output

    @patch(
        "fraisier.locking.deployment_lock",
        return_value=contextlib.nullcontext(),
    )
    @patch("fraisier.ship.health_poll.poll_health_for_version")
    @patch("fraisier.cli._helpers._get_deployer")
    @patch("subprocess.run")
    def test_ship_wait_deploy_verifies_health(
        self, mock_run, mock_get_deployer, mock_poll, _mock_lock, tmp_path
    ):
        """Ship --wait-deploy polls health endpoint after successful deploy."""
        mock_run.return_value = MagicMock(returncode=0, stdout="main")
        cfg = _setup_project(tmp_path, "1.0.0")

        # Add health check to fraises.yaml
        fraises_file = tmp_path / "fraises.yaml"
        config_data = yaml.safe_load(fraises_file.read_text())
        config_data["fraises"]["my_api"]["environments"]["production"][
            "health_check"
        ] = {"url": "http://example.com/health"}
        # Add branch mapping for deploy
        config_data["branch_mapping"] = {
            "main": {"fraise": "my_api", "environment": "production"}
        }
        fraises_file.write_text(yaml.dump(config_data))

        # Mock deployer with successful result
        mock_deployer = MagicMock()
        mock_deployer.execute.return_value = MagicMock(
            success=True, old_version="1.0.0", new_version="1.0.1"
        )
        mock_get_deployer.return_value = mock_deployer

        # Mock health poll result
        mock_poll.return_value = MagicMock(
            success=True, final_version="1.0.1", elapsed_seconds=2.0
        )

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--wait-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )

        assert result.exit_code == 0
        # Should show health verification
        assert "Verifying deployment" in result.output

    @patch(
        "fraisier.locking.deployment_lock",
        return_value=contextlib.nullcontext(),
    )
    @patch("fraisier.ship.health_poll.poll_health_for_version")
    @patch("fraisier.cli._helpers._get_deployer")
    @patch("subprocess.run")
    def test_ship_no_bump_wait_deploy_prints_unchanged_version_note(
        self, mock_run, mock_get_deployer, mock_poll, _mock_lock, tmp_path
    ):
        """ship --no-bump --wait-deploy clarifies that polling is for the
        re-deployed (unchanged) version, not a future release-PR deploy.

        Without the note, an operator using a bring-your-own release-please
        workflow could mistake the immediate health-poll success for the
        release-PR deploy they were expecting. See #234 design memo (§5).
        """
        mock_run.return_value = MagicMock(returncode=0, stdout="main")
        cfg = _setup_project(tmp_path, "1.0.0")

        # Wire health_check + branch mapping so the deploy path runs.
        fraises_file = tmp_path / "fraises.yaml"
        config_data = yaml.safe_load(fraises_file.read_text())
        config_data["fraises"]["my_api"]["environments"]["production"][
            "health_check"
        ] = {"url": "http://example.com/health"}
        config_data["branch_mapping"] = {
            "main": {"fraise": "my_api", "environment": "production"}
        }
        fraises_file.write_text(yaml.dump(config_data))

        # Deployer returns equal old/new — that's the --no-bump invariant.
        mock_deployer = MagicMock()
        mock_deployer.execute.return_value = MagicMock(
            success=True, old_version="1.0.0", new_version="1.0.0"
        )
        mock_get_deployer.return_value = mock_deployer

        mock_poll.return_value = MagicMock(
            success=True, final_version="1.0.0", elapsed_seconds=0.1
        )

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "--no-bump",
                "--wait-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )

        assert result.exit_code == 0
        # The honesty note: must mention no-bump context AND that this is
        # the current redeploy, not a future release-PR deploy.
        assert "no version change" in result.output.lower()
        assert "release" in result.output.lower()
        # And it must precede the standard "Verifying deployment" line so
        # the operator reads the explanation first.
        assert result.output.lower().index("no version change") < result.output.index(
            "Verifying deployment"
        )

    @patch("subprocess.run")
    def test_ship_skips_deploy_when_bare_repo_missing(self, mock_run, tmp_path):
        """ship skips local deploy gracefully when bare repo does not exist."""
        from fraisier.deployers.api import APIDeployer

        mock_run.return_value = MagicMock(returncode=0, stdout="main\n", stderr="")
        cfg_data = {
            "fraises": {
                "my_api": {
                    "type": "api",
                    "environments": {
                        "production": {
                            "name": "my-api",
                            "app_path": "/var/www/api",
                            "git_repo": "/var/git/api.dev.example.com.git",
                        },
                    },
                },
            },
            "branch_mapping": {
                "main": {"fraise": "my_api", "environment": "production"},
            },
        }
        cfg_file = tmp_path / "fraises.yaml"
        cfg_file.write_text(yaml.dump(cfg_data))
        _setup_project(tmp_path)

        mock_deployer = MagicMock(spec=APIDeployer)
        mock_deployer.bare_repo = tmp_path / "nonexistent.git"  # does not exist

        runner = CliRunner()
        with (
            patch("fraisier.config.get_config") as mock_gc,
            patch("fraisier.cli._helpers._get_deployer", return_value=mock_deployer),
        ):
            mock_cfg = MagicMock()
            mock_cfg.get_fraise_for_branch.return_value = {
                "fraise_name": "my_api",
                "environment": "production",
                "type": "api",
                "app_path": "/var/www/api",
                "git_repo": str(tmp_path / "nonexistent.git"),
            }
            mock_gc.return_value = mock_cfg

            result = runner.invoke(
                main,
                [
                    "-c",
                    str(cfg_file),
                    "ship",
                    "patch",
                    "--pyproject",
                    str(tmp_path / "pyproject.toml"),
                ],
            )

        assert result.exit_code == 0
        mock_deployer.execute.assert_not_called()
        assert "Skipping local deploy" in result.output
        assert "webhook" in result.output


class TestShipAutoMerge:
    """Test fraisier ship --auto-merge flag."""

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_create_pr")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_auto_merge_with_pr_flag(
        self, mock_enable, mock_create_pr, mock_run, tmp_path
    ):
        """--auto-merge enables auto-merge after PR creation."""
        mock_run.return_value = MagicMock(returncode=0)
        mock_create_pr.return_value = "https://github.com/user/repo/pull/1"
        mock_enable.return_value = None
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pr",
                "--pr-base",
                "main",
                "--auto-merge",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_called_once_with(
            "squash", pr_url="https://github.com/user/repo/pull/1"
        )

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_auto_merge_without_pr_flag_detects_pr(
        self, mock_enable, mock_run, tmp_path
    ):
        """--auto-merge without --pr calls _ship_enable_auto_merge with no pr_url (detection path)."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--auto-merge",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_called_once_with("squash")

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_auto_merge_merge_method_rebase(self, mock_enable, mock_run, tmp_path):
        """--merge-method rebase is forwarded to _ship_enable_auto_merge."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--auto-merge",
                "--merge-method",
                "rebase",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_called_once_with("rebase")

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_no_auto_merge_flag_skips_enable(self, mock_enable, mock_run, tmp_path):
        """Without --auto-merge, enable_auto_merge is never called."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_not_called()

    def test_dry_run_shows_auto_merge(self, tmp_path):
        """--dry-run with --auto-merge prints the auto-merge plan."""
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--auto-merge",
                "--merge-method",
                "squash",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "Auto-merge" in result.output
        assert "squash" in result.output

    def test_dry_run_without_auto_merge_omits_line(self, tmp_path):
        """--dry-run without --auto-merge does not print auto-merge line."""
        cfg = _setup_project(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        assert "Auto-merge" not in result.output


def _setup_project_with_auto_merge(tmp_path, merge_method="squash", auto_merge=True):
    """Create project with ship auto_merge config."""
    pp = tmp_path / "pyproject.toml"
    pp.write_text('[project]\nname = "myapp"\nversion = "1.0.0"\n')

    config = {
        "fraises": {
            "my_api": {
                "type": "api",
                "environments": {
                    "production": {"name": "my-api", "app_path": "/var/www/my-api"},
                },
            },
        },
        "ship": {
            "pr_base": "main",
            "auto_merge": auto_merge,
            "merge_method": merge_method,
        },
    }
    cfg = tmp_path / "fraises.yaml"
    cfg.write_text(yaml.dump(config))
    return str(cfg)


class TestShipAutoMergeConfig:
    """Test ship.auto_merge and ship.merge_method from fraises.yaml."""

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_config_auto_merge_true_enables_without_flag(
        self, mock_enable, mock_run, tmp_path
    ):
        """ship.auto_merge: true in fraises.yaml enables auto-merge without --auto-merge flag."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project_with_auto_merge(tmp_path)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_called_once()

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_config_merge_method_forwarded(self, mock_enable, mock_run, tmp_path):
        """ship.merge_method from fraises.yaml is forwarded to _ship_enable_auto_merge."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project_with_auto_merge(tmp_path, merge_method="rebase")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_called_once_with("rebase")

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_cli_flag_overrides_config_merge_method(
        self, mock_enable, mock_run, tmp_path
    ):
        """--merge-method CLI flag overrides ship.merge_method in fraises.yaml."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project_with_auto_merge(tmp_path, merge_method="rebase")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--merge-method",
                "merge",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_called_once_with("merge")

    @patch("subprocess.run")
    @patch("fraisier.cli.version._ship_enable_auto_merge")
    def test_config_auto_merge_false_does_not_enable(
        self, mock_enable, mock_run, tmp_path
    ):
        """ship.auto_merge: false (default) does not enable auto-merge."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project_with_auto_merge(tmp_path, auto_merge=False)

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        mock_enable.assert_not_called()


class TestShipVersionRace:
    """Test #232: ship detects version-bump races against origin at push time."""

    @patch("subprocess.run")
    def test_ship_aborts_when_origin_advanced_during_ci(self, mock_run, tmp_path):
        """#232: simulate operator A landing v1.0.1 while we ran CI on v1.0.0.

        The pipeline path runs a fetch + ``git show origin/<branch>:pyproject.toml``
        between ``run_verify_phase`` and ``git commit``. When origin's pyproject
        no longer matches the version we observed at start, ship must exit 1
        before committing.
        """
        cfg = _setup_project_with_pipeline(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="main\n", stderr="")
            if cmd[:2] == ["git", "show"] and "pyproject.toml" in cmd[-1]:
                return MagicMock(
                    returncode=0,
                    stdout='[project]\nname = "myapp"\nversion = "1.0.1"\n',
                    stderr="",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        from fraisier.ship.checks import CheckResult

        with patch("fraisier.ship.pipeline.run_check") as mock_check:
            mock_check.return_value = CheckResult(
                name="ok", success=True, output="", duration_seconds=0.1
            )

            runner = CliRunner()
            result = runner.invoke(
                main,
                [
                    "-c",
                    cfg,
                    "ship",
                    "patch",
                    "--no-deploy",
                    "--pyproject",
                    str(tmp_path / "pyproject.toml"),
                ],
            )

        assert result.exit_code == 1, result.output
        assert "Version race detected" in result.output
        assert "1.0.1" in result.output

        # No commit should have been issued
        calls = mock_run.call_args_list
        commit_calls = [c for c in calls if c[0] and "commit" in str(c[0][0])]
        assert not commit_calls, (
            f"ship should abort before committing on race; got: {commit_calls}"
        )

    @patch("subprocess.run")
    def test_ship_proceeds_when_origin_unchanged(self, mock_run, tmp_path):
        """Race check passes when origin's pyproject still matches starting version."""
        cfg = _setup_project_with_pipeline(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="main\n", stderr="")
            if cmd[:2] == ["git", "show"] and "pyproject.toml" in cmd[-1]:
                return MagicMock(
                    returncode=0,
                    stdout='[project]\nname = "myapp"\nversion = "1.0.0"\n',
                    stderr="",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        from fraisier.ship.checks import CheckResult

        with patch("fraisier.ship.pipeline.run_check") as mock_check:
            mock_check.return_value = CheckResult(
                name="ok", success=True, output="", duration_seconds=0.1
            )

            runner = CliRunner()
            result = runner.invoke(
                main,
                [
                    "-c",
                    cfg,
                    "ship",
                    "patch",
                    "--no-deploy",
                    "--pyproject",
                    str(tmp_path / "pyproject.toml"),
                ],
            )

        assert result.exit_code == 0, result.output
        assert "Version race detected" not in result.output

    @patch("subprocess.run")
    def test_ship_legacy_path_also_detects_race(self, mock_run, tmp_path):
        """The non-pipeline (legacy) ship path runs the same check."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="main\n", stderr="")
            if cmd[:2] == ["git", "show"] and "pyproject.toml" in cmd[-1]:
                return MagicMock(
                    returncode=0,
                    stdout='[project]\nname = "myapp"\nversion = "1.0.2"\n',
                    stderr="",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 1, result.output
        assert "Version race detected" in result.output
        assert "1.0.2" in result.output

    @patch("subprocess.run")
    def test_ship_dry_run_skips_race_check(self, mock_run, tmp_path):
        """--dry-run never fetches or aborts on race (no real push)."""
        mock_run.return_value = MagicMock(returncode=0)
        cfg = _setup_project(tmp_path, version="1.0.0")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--dry-run",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0
        fetch_calls = [
            c
            for c in mock_run.call_args_list
            if c[0] and isinstance(c[0][0], list) and c[0][0][:2] == ["git", "fetch"]
        ]
        assert not fetch_calls

    @patch("subprocess.run")
    def test_ship_fetch_runs_against_current_branch_by_default(
        self, mock_run, tmp_path
    ):
        """Without --pr, fetch targets origin/<current-branch>."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="feature-x\n", stderr="")
            if cmd[:2] == ["git", "show"] and "pyproject.toml" in cmd[-1]:
                return MagicMock(
                    returncode=0,
                    stdout='[project]\nname = "myapp"\nversion = "1.0.0"\n',
                    stderr="",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output

        fetch_calls = [
            c[0][0]
            for c in mock_run.call_args_list
            if c[0] and isinstance(c[0][0], list) and c[0][0][:2] == ["git", "fetch"]
        ]
        assert any(
            cmd[:5] == ["git", "fetch", "--quiet", "origin", "feature-x"]
            for cmd in fetch_calls
        ), f"expected fetch against origin/feature-x; got {fetch_calls}"

    @patch("fraisier.cli.version._ship_create_pr")
    @patch("subprocess.run")
    def test_ship_pr_flow_races_against_pr_base(
        self, mock_run, mock_create_pr, tmp_path
    ):
        """With --pr --pr-base dev, race check targets origin/dev (not the feature branch)."""
        cfg = _setup_project(tmp_path, version="1.0.0")
        mock_create_pr.return_value = "https://github.com/u/r/pull/1"

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="feature-x\n", stderr="")
            # origin/dev advanced to 1.0.1 during local CI
            if cmd[:2] == ["git", "show"] and cmd[-1] == "origin/dev:pyproject.toml":
                return MagicMock(
                    returncode=0,
                    stdout='[project]\nname = "myapp"\nversion = "1.0.1"\n',
                    stderr="",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pr",
                "--pr-base",
                "dev",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 1, result.output
        assert "Version race detected" in result.output
        assert "origin/dev" in result.output

        fetch_calls = [
            c[0][0]
            for c in mock_run.call_args_list
            if c[0] and isinstance(c[0][0], list) and c[0][0][:2] == ["git", "fetch"]
        ]
        assert any(
            cmd[:5] == ["git", "fetch", "--quiet", "origin", "dev"]
            for cmd in fetch_calls
        ), f"expected fetch against origin/dev; got {fetch_calls}"

    @patch("subprocess.run")
    def test_ship_aborts_restores_pyproject(self, mock_run, tmp_path):
        """On race abort, pyproject.toml is restored via `git checkout HEAD --`."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="main\n", stderr="")
            if cmd[:2] == ["git", "show"] and "pyproject.toml" in cmd[-1]:
                return MagicMock(
                    returncode=0,
                    stdout='[project]\nname = "myapp"\nversion = "1.0.1"\n',
                    stderr="",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 1
        restore_calls = [
            c[0][0]
            for c in mock_run.call_args_list
            if c[0]
            and isinstance(c[0][0], list)
            and c[0][0][:4] == ["git", "checkout", "HEAD", "--"]
        ]
        assert restore_calls, "expected pyproject.toml to be restored on race abort"
        assert any("pyproject.toml" in cmd for cmd in restore_calls)
        assert "restored to v1.0.0" in result.output

    @patch("subprocess.run")
    def test_ship_no_bump_race_recovery_message_differs(self, mock_run, tmp_path):
        """--no-bump race recovery says 'decide whether to abandon or re-bump'."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="main\n", stderr="")
            if cmd[:2] == ["git", "show"] and "pyproject.toml" in cmd[-1]:
                return MagicMock(
                    returncode=0,
                    stdout='[project]\nname = "myapp"\nversion = "1.0.1"\n',
                    stderr="",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "--no-bump",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 1
        assert "decide whether to abandon" in result.output

    @patch("subprocess.run")
    def test_ship_detached_head_skips_race_check(self, mock_run, tmp_path):
        """Detached HEAD reports as 'HEAD' — race check returns without fetching."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="HEAD\n", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output

        fetch_calls = [
            c
            for c in mock_run.call_args_list
            if c[0] and isinstance(c[0][0], list) and c[0][0][:2] == ["git", "fetch"]
        ]
        assert not fetch_calls

    @patch("subprocess.run")
    def test_ship_fetch_failure_warns_and_proceeds(self, mock_run, tmp_path):
        """A network failure on fetch prints a warning but does not abort ship."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="main\n", stderr="")
            if cmd[:2] == ["git", "fetch"]:
                return MagicMock(
                    returncode=128,
                    stdout="",
                    stderr="fatal: unable to access 'https://...': network unreachable",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Warning" in result.output
        assert "could not fetch" in result.output

    @patch("subprocess.run")
    def test_ship_fetch_branch_missing_silent(self, mock_run, tmp_path):
        """`couldn't find remote ref` means first push — no warning, just proceed."""
        cfg = _setup_project(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return MagicMock(returncode=0, stdout="brand-new-branch\n", stderr="")
            if cmd[:2] == ["git", "fetch"]:
                return MagicMock(
                    returncode=128,
                    stdout="",
                    stderr="fatal: couldn't find remote ref brand-new-branch",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "-c",
                cfg,
                "ship",
                "patch",
                "--no-deploy",
                # The race check is under test; tagging would warn about
                # the mocked git, so it is turned off.
                "--no-tag",
                "--pyproject",
                str(tmp_path / "pyproject.toml"),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Warning" not in result.output
        assert "could not fetch" not in result.output


class TestShipCommitNonZeroExit:
    """Regressions for #243: git commit may exit non-zero after the commit
    actually landed (transient gpg-agent stderr). Ship must detect the
    landed commit and proceed instead of aborting."""

    @patch("subprocess.run")
    def test_ship_pipeline_recovers_when_commit_lands_despite_nonzero_exit(
        self, mock_run, tmp_path
    ):
        """Pipeline path: git commit exits 128 but HEAD advanced to the
        release commit → ship proceeds to push."""
        cfg = _setup_project_with_pipeline(tmp_path, version="1.0.0")

        # Pre-commit `git rev-parse HEAD` returns baseline; post-commit
        # returns a different hash (HEAD advanced). git log -1 confirms
        # the subject is the release commit.
        state = {"commit_attempted": False}

        def side_effect(cmd, **kwargs):
            if cmd[:3] == ["git", "rev-parse", "HEAD"]:
                if not state["commit_attempted"]:
                    return MagicMock(returncode=0, stdout="aaaaaaa\n", stderr="")
                return MagicMock(returncode=0, stdout="bbbbbbb\n", stderr="")
            if cmd[:2] == ["git", "commit"]:
                state["commit_attempted"] = True
                # Faithfully simulate real subprocess.run semantics: when
                # called with check=True, a non-zero exit raises. The
                # current (buggy) code uses check=True, so this is the
                # symptom we need to surface. The fixed code switches to
                # check=False and inspects returncode itself.
                if kwargs.get("check"):
                    raise subprocess.CalledProcessError(
                        128,
                        cmd,
                        output="",
                        stderr="gpg: signing failed: Inappropriate ioctl for device\n",
                    )
                return MagicMock(
                    returncode=128,
                    stdout="",
                    stderr="gpg: signing failed: Inappropriate ioctl for device\n",
                    args=cmd,
                )
            if cmd[:4] == ["git", "log", "-1", "--format=%s"]:
                return MagicMock(returncode=0, stdout="release: v1.0.1\n", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        from fraisier.ship.checks import CheckResult

        with patch("fraisier.ship.pipeline.run_check") as mock_check:
            mock_check.return_value = CheckResult(
                name="ok", success=True, output="", duration_seconds=0.1
            )

            runner = CliRunner()
            result = runner.invoke(
                main,
                [
                    "-c",
                    cfg,
                    "ship",
                    "patch",
                    "--no-deploy",
                    "--pyproject",
                    str(tmp_path / "pyproject.toml"),
                ],
            )

        assert result.exit_code == 0, result.output
        commands = [c[0][0] for c in mock_run.call_args_list]
        push_calls = [cmd for cmd in commands if "push" in cmd]
        assert push_calls, (
            f"ship should have called git push after recovered commit; got: {commands}"
        )

    @patch("subprocess.run")
    def test_ship_pipeline_raises_when_commit_truly_fails(self, mock_run, tmp_path):
        """Pipeline path: git commit exits 128 AND HEAD did not advance →
        ship raises, surfacing git's stderr to the operator."""
        cfg = _setup_project_with_pipeline(tmp_path, version="1.0.0")

        def side_effect(cmd, **kwargs):
            # HEAD never advances — both pre- and post-commit return the
            # same hash, and the subject doesn't match the release commit.
            if cmd[:3] == ["git", "rev-parse", "HEAD"]:
                return MagicMock(returncode=0, stdout="aaaaaaa\n", stderr="")
            if cmd[:2] == ["git", "commit"]:
                return MagicMock(
                    returncode=128,
                    stdout="",
                    stderr="error: pathspec did not match\n",
                )
            if cmd[:4] == ["git", "log", "-1", "--format=%s"]:
                return MagicMock(
                    returncode=0, stdout="chore: prior commit\n", stderr=""
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        mock_run.side_effect = side_effect

        from fraisier.ship.checks import CheckResult

        with patch("fraisier.ship.pipeline.run_check") as mock_check:
            mock_check.return_value = CheckResult(
                name="ok", success=True, output="", duration_seconds=0.1
            )

            runner = CliRunner()
            result = runner.invoke(
                main,
                [
                    "-c",
                    cfg,
                    "ship",
                    "patch",
                    "--no-deploy",
                    "--pyproject",
                    str(tmp_path / "pyproject.toml"),
                ],
            )

        assert result.exit_code != 0, result.output
        # The captured stderr from git commit must be surfaced so the
        # operator can diagnose. CliRunner's default mix_stderr=True folds
        # err_console output into result.output.
        assert "pathspec did not match" in result.output
