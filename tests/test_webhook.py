"""Tests for webhook handler and FastAPI routes."""

import json
import os
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from fraisier.git import WebhookEvent
from fraisier.status import DeploymentStatusFile
from fraisier.webhook import (
    app,
    execute_deployment,
    process_webhook_event,
)


@pytest.fixture
def webhook_client():
    """Create test client for FastAPI app."""
    return TestClient(app)


@pytest.fixture
def sample_webhook_payload():
    """Sample GitHub webhook payload."""
    return {
        "ref": "refs/heads/main",
        "repository": {
            "name": "test-repo",
            "url": "https://github.com/test/test-repo",
        },
        "pusher": {
            "name": "developer",
            "email": "dev@example.com",
        },
        "commits": [
            {
                "id": "abc123def456",
                "message": "Deploy to production",
                "timestamp": "2026-01-22T10:30:00Z",
            }
        ],
    }


@pytest.fixture
def sample_webhook_event():
    """Sample normalized webhook event."""
    return WebhookEvent(
        provider="github",
        event_type="push",
        branch="main",
        commit_sha="abc123def456",
        sender="developer",
        is_push=True,
        is_ping=False,
    )


class TestExecuteDeployment:
    """Tests for execute_deployment background task."""

    @pytest.fixture(autouse=True)
    def _mock_lock(self, tmp_path):
        """Auto-redirect deployment lock to tmp_path for all tests in this class."""

        @contextmanager
        def tmp_lock(fraise_name):
            from fraisier.locking import file_deployment_lock as real_lock

            with real_lock(fraise_name, lock_dir=tmp_path) as path:
                yield path

        with patch("fraisier.webhook.deployment_lock", side_effect=tmp_lock):
            yield

    @pytest.mark.asyncio
    async def test_execute_deployment_api_success(self, test_db, mock_subprocess):
        """Test successful API deployment via webhook."""
        mock_subprocess.return_value = MagicMock(
            returncode=0,
            stdout="Deployment successful\n",
        )

        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
            "health_check": {"url": "http://localhost:8000/health", "timeout": 10},
        }

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                webhook_id=1,
                git_branch="main",
                git_commit="abc123",
            )

            # Verify deployment was recorded
            deployments = test_db.get_recent_deployments(limit=1)
            assert len(deployments) > 0
            assert deployments[0]["fraise_name"] == "my_api"
            assert deployments[0]["environment"] == "production"

    @pytest.mark.asyncio
    async def test_execute_deployment_with_webhook_link(self, test_db):
        """Test that webhook ID is linked to deployment."""
        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
            "health_check": {"url": "http://localhost:8000/health", "timeout": 10},
        }

        # Record a webhook event first
        webhook_id = test_db.record_webhook_event(
            event_type="push",
            payload=json.dumps({"test": "payload"}),
            branch="main",
            commit_sha="abc123",
            sender="dev",
            git_provider="github",
        )

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                webhook_id=webhook_id,
                git_branch="main",
                git_commit="abc123",
            )

            # Verify webhook was linked to deployment
            webhooks = test_db.get_recent_webhooks(limit=1)
            assert len(webhooks) > 0
            assert webhooks[0]["processed"] == 1
            assert webhooks[0]["fk_deployment"] is not None

    @pytest.mark.asyncio
    async def test_execute_deployment_etl_type(self, test_db, mock_subprocess):
        """Test ETL deployment via webhook."""
        mock_subprocess.return_value = MagicMock(returncode=0, stdout="ETL ran\n")

        fraise_config = {
            "type": "etl",
            "app_path": "/var/etl",
            "script_path": "scripts/pipeline.py",
        }

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="data_pipeline",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

            deployments = test_db.get_recent_deployments(limit=1)
            assert len(deployments) > 0
            assert deployments[0]["fraise_name"] == "data_pipeline"

    @pytest.mark.asyncio
    async def test_skips_when_commit_sha_already_deployed(self, test_db, caplog):
        """Duplicate commit SHA is skipped — no deployment executed."""
        caplog.set_level("INFO", logger="fraisier.webhook")
        current_status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="success",
            version="1.0.0",
            commit_sha="abc123",
        )

        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
        }

        with patch("fraisier.webhook.read_status", return_value=current_status):
            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_commit="abc123",
            )

        assert "already deployed" in caplog.text
        # No deployment should have been recorded
        deployments = test_db.get_recent_deployments(limit=1, fraise="my_api")
        assert len(deployments) == 0

    @pytest.mark.asyncio
    async def test_proceeds_when_commit_sha_differs(self, test_db, mock_subprocess):
        """New commit SHA proceeds with deployment."""
        current_status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="success",
            version="1.0.0",
            commit_sha="old_sha_111",
        )
        mock_subprocess.return_value = MagicMock(
            returncode=0,
            stdout="Deployment successful\n",
        )

        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
            "health_check": {"url": "http://localhost:8000/health", "timeout": 10},
        }

        with (
            patch("fraisier.webhook.read_status", return_value=current_status),
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_commit="new_sha_222",
                git_branch="main",
            )

        # Deployment should have proceeded
        deployments = test_db.get_recent_deployments(limit=1, fraise="my_api")
        assert len(deployments) > 0

    @pytest.mark.asyncio
    async def test_proceeds_when_no_prior_status(self, test_db, mock_subprocess):
        """First deployment (no status file) proceeds normally."""
        mock_subprocess.return_value = MagicMock(
            returncode=0,
            stdout="Deployment successful\n",
        )

        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
            "health_check": {"url": "http://localhost:8000/health", "timeout": 10},
        }

        with (
            patch("fraisier.webhook.read_status", return_value=None),
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_commit="first_sha",
                git_branch="main",
            )

        deployments = test_db.get_recent_deployments(limit=1, fraise="my_api")
        assert len(deployments) > 0

    @pytest.mark.asyncio
    async def test_execute_deployment_unknown_type_logs_error(self, test_db, caplog):
        """Test that unknown fraise type is logged."""
        fraise_config = {"type": "unknown"}

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="unknown_fraise",
                environment="production",
                fraise_config=fraise_config,
            )

            # Should log error about unknown type
            assert "Unknown fraise type" in caplog.text

    @pytest.mark.asyncio
    async def test_acquires_lock_during_deployment(
        self, test_db, mock_subprocess, tmp_path
    ):
        """Deployment acquires deployment_lock for the fraise."""
        mock_subprocess.return_value = MagicMock(
            returncode=0, stdout="Deployment successful\n"
        )

        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
            "health_check": {"url": "http://localhost:8000/health", "timeout": 10},
        }

        lock_acquired = []

        from fraisier.locking import file_deployment_lock as real_lock

        @contextmanager
        def tracking_lock(fraise_name):
            with real_lock(fraise_name, lock_dir=tmp_path) as path:
                lock_acquired.append(fraise_name)
                yield path

        with (
            patch("fraisier.webhook.read_status", return_value=None),
            patch("fraisier.webhook.get_config") as mock_config,
            patch(
                "fraisier.webhook.deployment_lock",
                side_effect=tracking_lock,
            ),
        ):
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_commit="new_sha",
                git_branch="main",
            )

        assert "my_api" in lock_acquired

    @pytest.mark.asyncio
    async def test_concurrent_deploy_rejected_by_lock(self, test_db, caplog):
        """Second deployment to same fraise is rejected when lock is held."""
        caplog.set_level("WARNING", logger="fraisier.webhook")
        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
        }

        from fraisier.errors import DeploymentLockError

        with (
            patch("fraisier.webhook.read_status", return_value=None),
            patch(
                "fraisier.webhook.deployment_lock",
                side_effect=DeploymentLockError("Deploy already running for my_api"),
            ),
        ):
            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_commit="sha_123",
            )

        assert "already running" in caplog.text.lower() or "lock" in caplog.text.lower()
        # No deployment should have been recorded
        deployments = test_db.get_recent_deployments(limit=1, fraise="my_api")
        assert len(deployments) == 0


class TestRunDeploymentErrorRecording:
    """Exception handlers in _run_deployment log errors properly."""

    @pytest.fixture(autouse=True)
    def _mock_lock(self, tmp_path):
        @contextmanager
        def tmp_lock(fraise_name):
            from fraisier.locking import file_deployment_lock as real_lock

            with real_lock(fraise_name, lock_dir=tmp_path) as path:
                yield path

        with patch("fraisier.webhook.deployment_lock", side_effect=tmp_lock):
            yield

    @pytest.mark.asyncio
    async def test_deployment_error_is_logged(self, test_db, caplog):
        """DeploymentError during _run_deployment is logged with context."""
        from fraisier.errors import DeploymentError

        caplog.set_level("ERROR")
        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
        }

        mock_deployer = MagicMock()
        mock_deployer.execute.side_effect = DeploymentError("migration failed")

        with (
            patch("fraisier.webhook.get_config") as mock_config,
            patch("fraisier.runners.runner_from_config"),
            patch(
                "fraisier.deployers.api.APIDeployer",
                return_value=mock_deployer,
            ),
        ):
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

        assert "migration failed" in caplog.text
        assert "my_api" in caplog.text

    @pytest.mark.asyncio
    async def test_unexpected_error_is_logged(self, test_db, caplog):
        """Unexpected exceptions during _run_deployment are logged."""
        caplog.set_level("ERROR")
        fraise_config = {
            "type": "api",
            "app_path": "/tmp/test-api",
            "systemd_service": "test-api.service",
        }

        mock_deployer = MagicMock()
        mock_deployer.execute.side_effect = RuntimeError("segfault")

        with (
            patch("fraisier.webhook.get_config") as mock_config,
            patch("fraisier.runners.runner_from_config"),
            patch(
                "fraisier.deployers.api.APIDeployer",
                return_value=mock_deployer,
            ),
        ):
            mock_config.return_value._config = {"git": {}}

            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

        assert "segfault" in caplog.text
        assert "Unexpected" in caplog.text


class TestSelfUpgradeWireUp:
    """`_run_deployment` invokes `maybe_self_upgrade` after a successful deploy
    (issue #162). Default is enabled; opt-out via `webhook.self_upgrade: false`."""

    @pytest.fixture(autouse=True)
    def _mock_lock(self, tmp_path):
        @contextmanager
        def tmp_lock(fraise_name):
            from fraisier.locking import file_deployment_lock as real_lock

            with real_lock(fraise_name, lock_dir=tmp_path) as path:
                yield path

        with patch("fraisier.webhook.deployment_lock", side_effect=tmp_lock):
            yield

    def _make_config(self, webhook_cfg: dict | None = None, project: str = "myproj"):
        cfg = MagicMock()
        cfg._config = {"git": {}}
        cfg.webhook = webhook_cfg if webhook_cfg is not None else {}
        cfg.project_name = project
        cfg.get_deploy_user.return_value = "deployer"
        return cfg

    def _success_result(self):
        return MagicMock(
            success=True,
            new_version="2.0.0",
            old_version="1.0.0",
            error_message=None,
        )

    @pytest.mark.asyncio
    async def test_invoked_on_successful_deploy_with_app_path(self, test_db):
        fraise_config = {
            "type": "api",
            "app_path": "/srv/app",
            "systemd_service": "test-api.service",
        }
        mock_deployer = MagicMock()
        mock_deployer.execute.return_value = self._success_result()

        with (
            patch("fraisier.webhook.get_config", return_value=self._make_config()),
            patch(
                "fraisier.deployers.api.APIDeployer",
                return_value=mock_deployer,
            ),
            patch("fraisier.webhook.maybe_self_upgrade") as mock_upgrade,
        ):
            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

        mock_upgrade.assert_called_once()
        kwargs = mock_upgrade.call_args.kwargs
        # First positional is app_path
        from pathlib import Path as _Path

        assert mock_upgrade.call_args.args[0] == _Path("/srv/app")
        assert kwargs["project_name"] == "myproj"
        assert kwargs["enabled"] is True

    @pytest.mark.asyncio
    async def test_not_invoked_on_failed_deploy(self, test_db):
        fraise_config = {
            "type": "api",
            "app_path": "/srv/app",
            "systemd_service": "test-api.service",
        }
        failed = MagicMock(
            success=False,
            new_version=None,
            old_version="1.0.0",
            error_message="boom",
        )
        mock_deployer = MagicMock()
        mock_deployer.execute.return_value = failed

        with (
            patch("fraisier.webhook.get_config", return_value=self._make_config()),
            patch(
                "fraisier.deployers.api.APIDeployer",
                return_value=mock_deployer,
            ),
            patch("fraisier.webhook.maybe_self_upgrade") as mock_upgrade,
        ):
            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

        mock_upgrade.assert_not_called()

    @pytest.mark.asyncio
    async def test_disabled_via_webhook_self_upgrade_false(self, test_db):
        fraise_config = {
            "type": "api",
            "app_path": "/srv/app",
            "systemd_service": "test-api.service",
        }
        mock_deployer = MagicMock()
        mock_deployer.execute.return_value = self._success_result()

        with (
            patch(
                "fraisier.webhook.get_config",
                return_value=self._make_config(webhook_cfg={"self_upgrade": False}),
            ),
            patch(
                "fraisier.deployers.api.APIDeployer",
                return_value=mock_deployer,
            ),
            patch("fraisier.webhook.maybe_self_upgrade") as mock_upgrade,
        ):
            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

        mock_upgrade.assert_called_once()
        assert mock_upgrade.call_args.kwargs["enabled"] is False

    @pytest.mark.asyncio
    async def test_exception_in_upgrade_does_not_break_deploy(self, test_db, caplog):
        fraise_config = {
            "type": "api",
            "app_path": "/srv/app",
            "systemd_service": "test-api.service",
        }
        mock_deployer = MagicMock()
        mock_deployer.execute.return_value = self._success_result()

        with (
            patch("fraisier.webhook.get_config", return_value=self._make_config()),
            patch(
                "fraisier.deployers.api.APIDeployer",
                return_value=mock_deployer,
            ),
            patch(
                "fraisier.webhook.maybe_self_upgrade",
                side_effect=RuntimeError("nope"),
            ),
        ):
            # Must complete without raising.
            await execute_deployment(
                fraise_name="my_api",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

    @pytest.mark.asyncio
    async def test_skipped_when_no_app_path(self, test_db):
        """ETL/docker_compose fraises without an app_path can't self-upgrade —
        the call must be skipped, not raise on a None path."""
        fraise_config = {
            "type": "etl",
            "script_path": "scripts/pipeline.py",
            # no app_path
        }
        mock_deployer = MagicMock()
        mock_deployer.execute.return_value = self._success_result()

        with (
            patch("fraisier.webhook.get_config", return_value=self._make_config()),
            patch(
                "fraisier.deployers.etl.ETLDeployer",
                return_value=mock_deployer,
            ),
            patch("fraisier.webhook.maybe_self_upgrade") as mock_upgrade,
        ):
            await execute_deployment(
                fraise_name="data_pipeline",
                environment="production",
                fraise_config=fraise_config,
                git_branch="main",
            )

        mock_upgrade.assert_not_called()


class TestProcessWebhookEvent:
    """Tests for process_webhook_event function."""

    def test_process_push_event_with_configured_fraise(self, test_db):
        """Test push event triggers deployment for configured fraise."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                    "app_path": "/tmp/api",
                }
            ]
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = BackgroundTasks()

            result = process_webhook_event(event, background_tasks, webhook_id=1)

            assert result["status"] == "deployment_triggered"
            assert result["fraise"] == "my_api"
            assert result["environment"] == "production"
            assert result["branch"] == "main"
            assert result["provider"] == "github"

    def test_dispatch_response_includes_estimate_for_fraise_with_database(
        self, test_db
    ):
        """#201: dispatch response carries estimated_duration_s + estimated_ready_at
        when the fraise has a `database` section with a strategy."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )
        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                    "app_path": "/tmp/api",
                    "database": {"strategy": "rebuild"},
                }
            ]
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            result = process_webhook_event(event, BackgroundTasks(), webhook_id=1)

        assert result["status"] == "deployment_triggered"
        assert "estimated_duration_s" in result
        assert isinstance(result["estimated_duration_s"], int)
        assert result["estimated_duration_s"] > 0
        assert "estimated_ready_at" in result
        assert result["estimated_ready_at"].endswith("Z")
        assert result["estimate_confidence"] in {"history", "fallback"}

    def test_dispatch_omits_estimate_for_fraise_without_database(self, test_db):
        """ETL/docker_compose fraises (no database section) don't get an estimate."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )
        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "etl_pipeline",
                    "environment": "production",
                    "type": "etl",
                    "script_path": "scripts/pipeline.py",
                }
            ]
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            result = process_webhook_event(event, BackgroundTasks(), webhook_id=1)

        assert result["status"] == "deployment_triggered"
        assert "estimated_duration_s" not in result
        assert "estimated_ready_at" not in result

    def test_dispatch_estimate_failure_does_not_break_response(self, test_db):
        """An estimator exception is swallowed; the deployment is still triggered."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )
        with (
            patch("fraisier.webhook.get_config") as mock_config,
            patch(
                "fraisier.webhook.build_estimate",
                side_effect=RuntimeError("boom"),
            ),
        ):
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                    "app_path": "/tmp/api",
                    "database": {"strategy": "rebuild"},
                }
            ]
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            result = process_webhook_event(event, BackgroundTasks(), webhook_id=1)

        assert result["status"] == "deployment_triggered"
        assert "estimated_duration_s" not in result

    def test_process_push_returns_skipped_when_deploy_locked(self, test_db):
        """Webhook returns 'skipped' when a deploy is already running."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )

        with (
            patch("fraisier.webhook.get_config") as mock_config,
            patch("fraisier.webhook.is_deployment_locked", return_value=True),
        ):
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                    "app_path": "/tmp/api",
                }
            ]
            mock_config_obj._config = {"deployment": {}}
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = BackgroundTasks()

            result = process_webhook_event(event, background_tasks, webhook_id=1)

            assert result["status"] == "skipped"
            assert result["reason"] == "deployment already running"
            assert result["fraise"] == "my_api"

    def test_process_push_event_no_configured_fraise(self):
        """Test push event with no configured fraise."""
        event = WebhookEvent(
            provider="gitlab",
            event_type="push",
            branch="feature/xyz",
            commit_sha="xyz789",
            sender="dev",
            is_push=True,
            is_ping=False,
        )

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = []
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = BackgroundTasks()

            result = process_webhook_event(event, background_tasks, webhook_id=1)

            assert result["status"] == "ignored"
            assert "No fraise configured" in result["reason"]
            assert result["provider"] == "gitlab"

    def test_process_ping_event(self):
        """Test ping event returns pong."""
        event = WebhookEvent(
            provider="github",
            event_type="ping",
            branch=None,
            commit_sha=None,
            sender=None,
            is_push=False,
            is_ping=True,
        )

        from fastapi import BackgroundTasks

        background_tasks = BackgroundTasks()

        result = process_webhook_event(event, background_tasks, webhook_id=1)

        assert result["status"] == "pong"
        assert result["provider"] == "github"
        assert "Webhook configured successfully" in result["message"]

    def test_process_other_events_ignored(self):
        """Test that PR events are ignored."""
        event = WebhookEvent(
            provider="github",
            event_type="pull_request",
            branch="feature/new",
            commit_sha="def456",
            sender="dev",
            is_push=False,
            is_ping=False,
        )

        from fastapi import BackgroundTasks

        background_tasks = BackgroundTasks()

        result = process_webhook_event(event, background_tasks, webhook_id=1)

        assert result["status"] == "ignored"
        assert result["event"] == "pull_request"


class TestMultiFraiseDispatch:
    """Tests for multi-fraise branch mapping dispatch."""

    def test_multi_fraise_branch_creates_multiple_tasks(self, test_db):
        """Push to branch with 3 mapped fraises creates 3 background tasks."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
        )

        configs = [
            {"fraise_name": "api_a", "environment": "prod", "type": "api"},
            {"fraise_name": "api_b", "environment": "prod", "type": "api"},
            {"fraise_name": "worker", "environment": "prod", "type": "etl"},
        ]

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = configs
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = MagicMock(spec=BackgroundTasks)

            result = process_webhook_event(event, background_tasks, webhook_id=1)

        assert result["status"] == "deployments_triggered"
        assert len(result["deployments"]) == 3
        assert background_tasks.add_task.call_count == 3

    def test_single_fraise_branch_still_works(self, test_db):
        """Push to branch with 1 mapped fraise creates 1 background task."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
        )

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {"fraise_name": "my_api", "environment": "prod", "type": "api"},
            ]
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = MagicMock(spec=BackgroundTasks)

            result = process_webhook_event(event, background_tasks, webhook_id=1)

        assert result["status"] == "deployment_triggered"
        assert background_tasks.add_task.call_count == 1

    def test_locked_fraise_skipped_others_still_deploy(self, test_db):
        """If one fraise is locked, others still deploy."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
        )

        configs = [
            {"fraise_name": "api_a", "environment": "prod", "type": "api"},
            {"fraise_name": "api_b", "environment": "prod", "type": "api"},
        ]

        def locked_check(name, lock_dir=None):
            return name == "api_a"

        with (
            patch("fraisier.webhook.get_config") as mock_config,
            patch("fraisier.webhook.is_deployment_locked", side_effect=locked_check),
        ):
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = configs
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = MagicMock(spec=BackgroundTasks)

            result = process_webhook_event(event, background_tasks, webhook_id=1)

        # api_b should deploy, api_a should be skipped
        assert background_tasks.add_task.call_count == 1
        assert len(result["deployments"]) == 2


class TestDrainingFlagDispatch:
    """Tests for self-upgrade drain coordination at dispatch time (#246)."""

    def _push_event(self) -> WebhookEvent:
        return WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )

    def test_dispatch_returns_draining_when_flag_present(self, test_db, tmp_path):
        """When ``.draining`` exists in lock_dir, every fraise is marked draining
        and no background task is queued."""
        from fraisier.locking import DRAINING_FLAG_NAME

        (tmp_path / DRAINING_FLAG_NAME).touch()
        configs = [
            {"fraise_name": "api_a", "environment": "staging", "type": "api"},
            {"fraise_name": "api_b", "environment": "staging", "type": "api"},
        ]
        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = configs
            mock_config_obj.deployment.lock_dir = str(tmp_path)
            mock_config_obj.webhook = {}
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = MagicMock(spec=BackgroundTasks)
            result = process_webhook_event(
                self._push_event(), background_tasks, webhook_id=1
            )

        assert background_tasks.add_task.call_count == 0
        assert result["status"] == "deployments_triggered"
        for dep in result["deployments"]:
            assert dep["status"] == "draining"
            assert dep["reason"] == "self-upgrade in progress"
            assert dep["retry_after_s"] == 60

    def test_dispatch_when_lock_dir_unresolvable_skips_drain_check(self, test_db):
        """When lock_dir cannot be resolved, dispatch proceeds normally."""
        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {"fraise_name": "my_api", "environment": "prod", "type": "api"},
            ]
            # _get_lock_dir catches AttributeError → returns None; the deployment
            # property raising attribute access models the "config missing" path.
            from unittest.mock import PropertyMock

            type(mock_config_obj).deployment = PropertyMock(
                side_effect=AttributeError("no deployment")
            )
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = MagicMock(spec=BackgroundTasks)
            result = process_webhook_event(
                self._push_event(), background_tasks, webhook_id=1
            )

        assert result["status"] == "deployment_triggered"
        assert background_tasks.add_task.call_count == 1

    def test_lifespan_clears_stale_draining_flag(self, tmp_path):
        """A flag left by a crashed worker is cleared on webhook startup."""
        from fraisier.locking import DRAINING_FLAG_NAME

        flag = tmp_path / DRAINING_FLAG_NAME
        flag.touch()

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.deployment.lock_dir = str(tmp_path)
            mock_config.return_value = mock_config_obj
            from fraisier.webhook import app as webhook_app

            with TestClient(webhook_app):
                assert not flag.exists()


class TestSighupConfigReload:
    """``lifespan`` wires SIGHUP to a config reload, safely (#278)."""

    def test_registered_handler_resets_config(self):
        """The SIGHUP handler installed on the loop calls reset_config()."""
        import asyncio
        import signal

        from fraisier import webhook

        if not hasattr(signal, "SIGHUP"):
            pytest.skip("SIGHUP not available on this platform")  # ty: ignore[too-many-positional-arguments]

        captured: dict[str, object] = {}

        async def _run() -> None:
            loop = asyncio.get_running_loop()
            real_add = loop.add_signal_handler

            def _spy(sig, cb, *a):
                captured["sig"] = sig
                captured["cb"] = cb
                return real_add(sig, cb, *a)

            with patch.object(loop, "add_signal_handler", side_effect=_spy):
                result_loop = webhook._install_sighup_reload()

            assert result_loop is loop
            assert captured["sig"] == signal.SIGHUP

            # Invoke the registered callback directly (deterministic — no
            # dependence on real signal-delivery timing) and prove it reloads.
            with patch("fraisier.webhook.reset_config") as mock_reset:
                captured["cb"]()  # ty: ignore[call-non-callable]
                assert mock_reset.called

            webhook._remove_sighup_reload(loop)

        asyncio.run(_run())

    def test_registration_failure_is_swallowed(self):
        """A loop that can't take signal handlers degrades to no handler (B1).

        Starlette's TestClient runs the loop off the main thread, where
        add_signal_handler raises — startup must not crash.
        """
        import asyncio
        import signal

        from fraisier import webhook

        if not hasattr(signal, "SIGHUP"):
            pytest.skip("SIGHUP not available on this platform")  # ty: ignore[too-many-positional-arguments]

        async def _run() -> None:
            loop = asyncio.get_running_loop()
            with patch.object(
                loop,
                "add_signal_handler",
                side_effect=RuntimeError("loop not on main thread"),
            ):
                assert webhook._install_sighup_reload() is None

        asyncio.run(_run())

    def test_lifespan_enters_under_testclient(self, tmp_path):
        """Entering the real lifespan under TestClient must not raise (B1)."""
        from fraisier.webhook import app as webhook_app

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.deployment.lock_dir = str(tmp_path)
            mock_config.return_value = mock_config_obj

            # No exception on enter/exit of the lifespan context.
            with TestClient(webhook_app):
                pass


class TestUnavailableHelper:
    """``_unavailable`` builds a 503 JSONResponse with the right header."""

    def test_unavailable_response_carries_retry_after_header(self):
        from fraisier.webhook import _unavailable

        resp = _unavailable(60, [{"fraise": "api", "status": "draining"}])
        assert resp.status_code == 503
        assert resp.headers["retry-after"] == "60"

    def test_unavailable_response_body_has_recovery_hint(self):
        import json

        from fraisier.webhook import _unavailable

        resp = _unavailable(60, [{"fraise": "api", "status": "draining"}])
        body = json.loads(bytes(resp.body))
        assert body["error_type"] == "service_unavailable"
        assert "self-upgrade" in body["recovery_hint"].lower()
        assert body["deployments"][0]["fraise"] == "api"


class TestIsDrainingResponse:
    """``_is_draining_response`` predicate."""

    def test_flat_draining_response(self):
        from fraisier.webhook import _is_draining_response

        assert _is_draining_response({"status": "draining"}) is True

    def test_multi_fraise_with_draining_member(self):
        from fraisier.webhook import _is_draining_response

        payload = {
            "status": "deployments_triggered",
            "deployments": [{"status": "draining"}],
        }
        assert _is_draining_response(payload) is True

    def test_non_draining_response(self):
        from fraisier.webhook import _is_draining_response

        assert (
            _is_draining_response(
                {
                    "status": "deployments_triggered",
                    "deployments": [{"status": "deployment_triggered"}],
                }
            )
            is False
        )


class TestEndpointDrainingTo503:
    """End-to-end: a flagged ``lock_dir`` flips the endpoint response to 503."""

    def _stub_provider(self, mock_get_provider):
        provider = MagicMock()
        provider.verify_webhook_signature.return_value = True
        provider.parse_webhook_event.return_value = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="developer",
            is_push=True,
            is_ping=False,
        )
        mock_get_provider.return_value = provider
        return provider

    def _stub_config(self, mock_config, lock_dir, webhook_overrides=None):
        cfg = MagicMock()
        cfg.get_fraises_for_branch.return_value = [
            {"fraise_name": "my_api", "environment": "staging", "type": "api"}
        ]
        cfg.deployment.lock_dir = str(lock_dir)
        cfg.webhook = webhook_overrides or {}
        cfg.get_git_provider_config.return_value = {"provider": "github"}
        mock_config.return_value = cfg
        return cfg

    def test_webhook_returns_503_when_draining(self, webhook_client, test_db, tmp_path):
        from fraisier.locking import DRAINING_FLAG_NAME

        (tmp_path / DRAINING_FLAG_NAME).touch()

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            response = webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-draining-503-001",
                },
            )

        assert response.status_code == 503
        assert response.headers["retry-after"] == "60"
        body = response.json()
        assert body["error_type"] == "service_unavailable"
        assert body["deployments"][0]["status"] == "draining"
        assert body["deployments"][0]["retry_after_s"] == 60

    def test_503_body_carries_the_flag_age(self, webhook_client, test_db, tmp_path):
        """How long the upgrade has been running is the diagnostic number.

        40 seconds is a healthy upgrade; six hours is a corpse. A caller that
        logs the response body should be able to tell them apart without
        shell access to the host.
        """
        import os
        import time as _time

        from fraisier.locking import DRAINING_FLAG_NAME

        flag = tmp_path / DRAINING_FLAG_NAME
        flag.touch()
        past = _time.time() - 300
        os.utime(flag, (past, past))

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            response = webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-draining-age-001",
                },
            )

        assert response.status_code == 503
        age = response.json()["deployments"][0]["draining_age_s"]
        assert 299 <= age <= 330

    def test_503_body_leaks_no_host_detail(self, webhook_client, test_db, tmp_path):
        """It goes to an unauthenticated caller: an age, and nothing else."""
        from fraisier.locking import DRAINING_FLAG_NAME

        (tmp_path / DRAINING_FLAG_NAME).touch()

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            response = webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-draining-noleak-001",
                },
            )

        assert str(tmp_path) not in response.text
        assert "/var/lib/fraisier" not in response.text

    def test_refusal_warning_names_the_age_and_the_worker_log(
        self, webhook_client, test_db, tmp_path, caplog
    ):
        """The operator holding a 503 needs to know where the rest of it went.

        Everything after the spawn runs in a detached worker whose output
        never reaches the journal, so the WARNING has to say so.
        """
        import logging as _logging
        import os
        import time as _time

        from fraisier.locking import DRAINING_FLAG_NAME

        flag = tmp_path / DRAINING_FLAG_NAME
        flag.touch()
        past = _time.time() - 420
        os.utime(flag, (past, past))

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
            caplog.at_level(_logging.WARNING, logger="fraisier.webhook"),
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-draining-warn-001",
                },
            )

        assert "420s ago" in caplog.text
        assert "/var/lib/fraisier/self-upgrade" in caplog.text

    def test_draining_predicate_still_elevates_the_enriched_payload(self):
        """The single integration point that turns the dict into a 503.

        Its docstring says any new caller must call it; adding a field must
        not slip past it either.
        """
        from fraisier.webhook import _is_draining_response

        assert (
            _is_draining_response(
                {
                    "status": "draining",
                    "retry_after_s": 60,
                    "draining_age_s": 300,
                }
            )
            is True
        )
        assert (
            _is_draining_response(
                {
                    "status": "deployments_triggered",
                    "deployments": [
                        {"status": "draining", "draining_age_s": 300},
                    ],
                }
            )
            is True
        )

    def test_stale_flag_past_the_budget_lets_the_deploy_through(
        self, webhook_client, test_db, tmp_path
    ):
        """The reported failure was a host refusing everything, forever.

        A worker killed without a webhook restart leaves the flag up and no
        lifespan hook ever fires. Past the budget the flag is ignored — a
        wrongly permitted deploy is loud and recoverable, a wrongly refused
        one is neither.
        """
        import os
        import time as _time

        from fraisier.locking import DRAINING_FLAG_NAME

        flag = tmp_path / DRAINING_FLAG_NAME
        flag.touch()
        past = _time.time() - 7200
        os.utime(flag, (past, past))

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
            patch("fraisier.webhook.execute_deployment"),
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            response = webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-stale-flag-through-001",
                },
            )

        assert response.status_code != 503
        assert flag.exists(), "the flag is evidence; only its authority expires"

    def test_flag_budget_reads_config(self, tmp_path):
        from fraisier.webhook import _self_upgrade_flag_max_age_s

        cfg = MagicMock()
        cfg.webhook = {"self_upgrade_flag_max_age_s": 120}
        with patch("fraisier.webhook.get_config", return_value=cfg):
            assert _self_upgrade_flag_max_age_s() == 120

    def test_flag_budget_defaults_to_an_hour(self, tmp_path):
        from fraisier.webhook import _self_upgrade_flag_max_age_s

        cfg = MagicMock()
        cfg.webhook = {}
        with patch("fraisier.webhook.get_config", return_value=cfg):
            assert _self_upgrade_flag_max_age_s() == 3600

    def test_flag_budget_falls_back_on_garbage(self, tmp_path):
        """Same tolerance ``_retry_after_seconds`` already has.

        A host that cannot read its own config must make the call the default
        makes, not raise inside a request.
        """
        from fraisier.webhook import _self_upgrade_flag_max_age_s

        cfg = MagicMock()
        cfg.webhook = {"self_upgrade_flag_max_age_s": "soon"}
        with patch("fraisier.webhook.get_config", return_value=cfg):
            assert _self_upgrade_flag_max_age_s() == 3600

        with patch("fraisier.webhook.get_config", side_effect=FileNotFoundError):
            assert _self_upgrade_flag_max_age_s() == 3600

    def test_a_refusal_is_recorded_per_matched_target(
        self, webhook_client, test_db, tmp_path
    ):
        """503 is right; the request vanishing afterwards is not.

        ``_dispatch_deployment`` has already resolved ``fraise_configs``
        before the draining check, so every target the push would have
        deployed is known at the moment it is refused.
        """
        from fraisier.locking import DRAINING_FLAG_NAME
        from fraisier.refused_dispatch_record import read_refused_dispatches

        (tmp_path / DRAINING_FLAG_NAME).touch()

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            self._stub_provider(mock_get_provider)
            cfg = self._stub_config(mock_config, tmp_path)
            cfg.get_fraises_for_branch.return_value = [
                {"fraise_name": "my_api", "environment": "staging", "type": "api"},
                {"fraise_name": "my_api", "environment": "production", "type": "api"},
            ]

            webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-refusal-recorded-001",
                },
            )

        entries = read_refused_dispatches(tmp_path)
        assert {(e.fraise, e.environment) for e in entries} == {
            ("my_api", "staging"),
            ("my_api", "production"),
        }
        assert all(e.branch == "main" for e in entries)

    def test_a_failing_ledger_write_still_answers_503(
        self, webhook_client, test_db, tmp_path
    ):
        """The webhook's job at that moment is to answer.

        The ledger is best-effort underneath it, never in front of it.
        """
        from fraisier.locking import DRAINING_FLAG_NAME

        (tmp_path / DRAINING_FLAG_NAME).touch()

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
            patch(
                "fraisier.webhook.record_refused_dispatch",
                side_effect=OSError("disk full"),
            ),
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            response = webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-refusal-ledger-oserror-001",
                },
            )

        assert response.status_code == 503
        assert response.json()["deployments"][0]["status"] == "draining"

    def _entries(self, tmp_path):
        from fraisier.refused_dispatch_record import read_refused_dispatches

        return {(e.fraise, e.environment) for e in read_refused_dispatches(tmp_path)}

    def _seed(self, tmp_path):
        from fraisier.refused_dispatch_record import record_refused_dispatch

        for env in ("staging", "production"):
            record_refused_dispatch(
                tmp_path,
                fraise="my_api",
                environment=env,
                branch="main",
                commit_sha="abc",
                webhook_id=1,
            )

    async def _deploy(self, tmp_path, *, success: bool):
        from fraisier.webhook import _run_deployment

        cfg = MagicMock()
        cfg.deployment.lock_dir = str(tmp_path)
        cfg.webhook = {"self_upgrade": False}
        cfg.project_name = "proj"

        deployer = MagicMock()
        deployer.execute.return_value = SimpleNamespace(
            success=success,
            new_version="1.1.0",
            old_version="1.0.0",
            error_message="boom",
        )
        db = MagicMock()
        db.get_recent_deployments.return_value = []

        with (
            patch("fraisier.webhook.get_config", return_value=cfg),
            patch("fraisier.deployers.api.APIDeployer", return_value=deployer),
            patch("fraisier.webhook.maybe_apply_deferred_restarts"),
        ):
            await _run_deployment(
                "my_api",
                "staging",
                {"fraise_name": "my_api", "type": "api"},
                None,
                "main",
                None,
                db,
            )

    @pytest.mark.asyncio
    async def test_a_successful_deploy_discharges_only_its_own_target(
        self, tmp_path, test_db
    ):
        """The rule that makes the ledger worth having.

        Clearing on a restart would mean the upgrade's own restart erases the
        record of what it displaced — the exact shape of the bug this closes.
        """
        self._seed(tmp_path)
        await self._deploy(tmp_path, success=True)
        assert self._entries(tmp_path) == {("my_api", "production")}

    @pytest.mark.asyncio
    async def test_a_failed_deploy_discharges_nothing(self, tmp_path, test_db):
        """A deploy that ran and failed is a different fact, recorded
        elsewhere. It does not settle "a request was dropped"."""
        self._seed(tmp_path)
        await self._deploy(tmp_path, success=False)
        assert self._entries(tmp_path) == {
            ("my_api", "staging"),
            ("my_api", "production"),
        }

    def test_a_stale_flag_that_lets_the_deploy_through_records_nothing(
        self, webhook_client, test_db, tmp_path
    ):
        """Nothing was refused, so nothing is owed."""
        import os
        import time as _time

        from fraisier.locking import DRAINING_FLAG_NAME
        from fraisier.refused_dispatch_record import read_refused_dispatches

        flag = tmp_path / DRAINING_FLAG_NAME
        flag.touch()
        past = _time.time() - 7200
        os.utime(flag, (past, past))

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
            patch("fraisier.webhook.execute_deployment"),
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-stale-flag-no-record-001",
                },
            )

        assert read_refused_dispatches(tmp_path) == []

    def test_legacy_github_endpoint_returns_503_when_draining(
        self, webhook_client, test_db, tmp_path
    ):
        """``/webhook/github`` delegates to ``generic_webhook`` — same 503 shape."""
        from fraisier.locking import DRAINING_FLAG_NAME

        (tmp_path / DRAINING_FLAG_NAME).touch()

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(mock_config, tmp_path)

            response = webhook_client.post(
                "/webhook/github",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-draining-legacy-503-001",
                },
            )

        assert response.status_code == 503
        assert response.headers["retry-after"] == "60"

    def test_retry_after_reads_config_value(self, webhook_client, test_db, tmp_path):
        """The header and body's retry_after_s come from the same config knob."""
        from fraisier.locking import DRAINING_FLAG_NAME

        (tmp_path / DRAINING_FLAG_NAME).touch()

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_config,
        ):
            self._stub_provider(mock_get_provider)
            self._stub_config(
                mock_config,
                tmp_path,
                webhook_overrides={"self_upgrade_retry_after_s": 30},
            )

            response = webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-retry-after-config-001",
                },
            )

        assert response.status_code == 503
        assert response.headers["retry-after"] == "30"
        assert response.json()["deployments"][0]["retry_after_s"] == 30


class TestWebhookRoutes:
    """Tests for FastAPI webhook routes."""

    def test_health_check_endpoint(self, webhook_client):
        """Test /health endpoint."""
        response = webhook_client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "fraisier-webhook"

    def test_list_providers_endpoint(self, webhook_client):
        """Test /providers endpoint."""
        response = webhook_client.get("/providers")
        assert response.status_code == 200
        data = response.json()
        assert "providers" in data
        assert "github" in data["providers"]
        assert "gitlab" in data["providers"]
        assert "gitea" in data["providers"]
        assert "bitbucket" in data["providers"]
        assert "configured" in data

    def test_list_fraises_endpoint(self, webhook_client, sample_config):
        """Test /fraises endpoint."""
        token = "a-webhook-secret-of-at-least-32-chars"
        with (
            patch("fraisier.webhook.get_config") as mock_config,
            patch("fraisier.webhook._collect_webhook_secrets", return_value=[token]),
        ):
            mock_config.return_value = sample_config

            response = webhook_client.get(
                "/fraises", headers={"X-Deployment-Token": token}
            )
            assert response.status_code == 200
            data = response.json()
            assert "fraises" in data
            assert len(data["fraises"]) > 0

    def test_webhook_post_invalid_signature(
        self, webhook_client, sample_webhook_payload
    ):
        """Test webhook with invalid signature is rejected."""
        response = webhook_client.post(
            "/webhook",
            json=sample_webhook_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": "sha256=invalid_signature",
            },
        )
        assert response.status_code == 401
        data = response.json()
        assert data["error_type"] == "authentication_error"

    def test_webhook_post_malformed_json(self, webhook_client):
        """Test webhook with malformed JSON is rejected."""
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_get_provider.return_value = mock_provider

            response = webhook_client.post(
                "/webhook",
                content=b"not json",
                headers={"X-GitHub-Event": "push"},
            )
        assert response.status_code == 400
        data = response.json()
        assert data["error_type"] == "validation_error"

    def test_webhook_post_unknown_provider(
        self, webhook_client, sample_webhook_payload, monkeypatch
    ):
        """An unknown configured provider is a 400."""
        monkeypatch.setenv("FRAISIER_GIT_PROVIDER", "unknown")
        response = webhook_client.post("/webhook", json=sample_webhook_payload)
        assert response.status_code == 400

    def test_the_query_does_not_choose_the_provider(
        self, webhook_client, sample_webhook_payload
    ):
        """?provider= is ignored: the configured (default github) one applies."""
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_get_provider.return_value.verify_webhook_signature.return_value = False
            response = webhook_client.post(
                "/webhook?provider=unknown",
                json=sample_webhook_payload,
            )
        assert response.status_code == 401
        assert mock_get_provider.call_args[0][0] == "github"

    def test_webhook_provider_auto_detection_github(self, webhook_client, test_db):
        """Without configuration the provider is GitHub."""
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_provider.parse_webhook_event.return_value = WebhookEvent(
                provider="github",
                event_type="ping",
                branch=None,
                commit_sha=None,
                sender=None,
                is_push=False,
                is_ping=True,
            )
            mock_get_provider.return_value = mock_provider

            response = webhook_client.post(
                "/webhook",
                json={"zen": "test"},
                headers={
                    "X-GitHub-Event": "ping",
                    "X-GitHub-Delivery": "test-autodetect-001",
                },
            )

            assert response.status_code == 200
            # Verify provider was detected
            mock_get_provider.assert_called()
            call_args = mock_get_provider.call_args
            assert call_args[0][0] == "github"

    def test_webhook_provider_auto_detection_gitlab(
        self, webhook_client, test_db, monkeypatch
    ):
        """The configured provider (gitlab) judges a GitLab delivery."""
        monkeypatch.setenv("FRAISIER_GIT_PROVIDER", "gitlab")
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_provider.parse_webhook_event.return_value = WebhookEvent(
                provider="gitlab",
                event_type="ping",
                branch=None,
                commit_sha=None,
                sender=None,
                is_push=False,
                is_ping=True,
            )
            mock_get_provider.return_value = mock_provider

            response = webhook_client.post(
                "/webhook",
                json={"hook": "test"},
                headers={"X-Gitlab-Event": "ping"},
            )

            assert response.status_code == 200
            # Verify provider was detected
            mock_get_provider.assert_called()
            call_args = mock_get_provider.call_args
            assert call_args[0][0] == "gitlab"

    def test_webhook_records_event_in_database(self, webhook_client, test_db):
        """Test webhook event is recorded in database."""
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_provider.parse_webhook_event.return_value = WebhookEvent(
                provider="github",
                event_type="push",
                branch="main",
                commit_sha="abc123",
                sender="developer",
                is_push=True,
                is_ping=False,
            )
            mock_get_provider.return_value = mock_provider

            payload = {"test": "data"}
            response = webhook_client.post(
                "/webhook",
                json=payload,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-db-record-001",
                },
            )

            assert response.status_code == 200

            # Verify event was recorded
            webhooks = test_db.get_recent_webhooks(limit=1)
            assert len(webhooks) > 0
            assert webhooks[0]["event_type"] == "push"
            assert webhooks[0]["branch_name"] == "main"
            assert webhooks[0]["commit_sha"] == "abc123"
            assert webhooks[0]["sender"] == "developer"
            assert webhooks[0]["git_provider"] == "github"

    def test_github_legacy_endpoint(self, webhook_client, test_db):
        """Test legacy /webhook/github endpoint still works."""
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_provider.parse_webhook_event.return_value = WebhookEvent(
                provider="github",
                event_type="ping",
                branch=None,
                commit_sha=None,
                sender=None,
                is_push=False,
                is_ping=True,
            )
            mock_get_provider.return_value = mock_provider

            response = webhook_client.post(
                "/webhook/github",
                json={"zen": "test"},
                headers={"X-GitHub-Delivery": "test-legacy-001"},
            )

            assert response.status_code == 200
            assert response.json()["status"] == "pong"


class TestMultiProviderRouting:
    """Tests for multi-provider webhook routing."""

    def test_a_header_naming_another_provider_is_ignored(
        self, webhook_client, monkeypatch
    ):
        monkeypatch.setenv("FRAISIER_GIT_PROVIDER", "gitlab")
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_get_provider.return_value.verify_webhook_signature.return_value = False
            response = webhook_client.post(
                "/webhook", json={"zen": "x"}, headers={"X-Gitea-Event": "push"}
            )
        assert response.status_code == 401
        assert mock_get_provider.call_args[0][0] == "gitlab"

    def _mock_provider_push(self, provider_name, mock_get_provider):
        """Set up a mock provider that returns a push event."""
        mock_provider = MagicMock()
        mock_provider.verify_webhook_signature.return_value = True
        mock_provider.parse_webhook_event.return_value = WebhookEvent(
            provider=provider_name,
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )
        mock_get_provider.return_value = mock_provider
        return mock_provider

    def test_webhook_auto_detection_gitea(self, webhook_client, test_db, monkeypatch):
        """The configured provider (gitea) judges a Gitea delivery."""
        monkeypatch.setenv("FRAISIER_GIT_PROVIDER", "gitea")
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_provider.parse_webhook_event.return_value = WebhookEvent(
                provider="gitea",
                event_type="ping",
                branch=None,
                commit_sha=None,
                sender=None,
                is_push=False,
                is_ping=True,
            )
            mock_get_provider.return_value = mock_provider

            response = webhook_client.post(
                "/webhook",
                json={"zen": "test"},
                headers={"X-Gitea-Event": "ping"},
            )

            assert response.status_code == 200
            mock_get_provider.assert_called()
            assert mock_get_provider.call_args[0][0] == "gitea"

    def test_webhook_auto_detection_bitbucket(
        self, webhook_client, test_db, monkeypatch
    ):
        """The configured provider (bitbucket) judges a Bitbucket delivery."""
        monkeypatch.setenv("FRAISIER_GIT_PROVIDER", "bitbucket")
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_provider.parse_webhook_event.return_value = WebhookEvent(
                provider="bitbucket",
                event_type="ping",
                branch=None,
                commit_sha=None,
                sender=None,
                is_push=False,
                is_ping=True,
            )
            mock_get_provider.return_value = mock_provider

            response = webhook_client.post(
                "/webhook",
                json={"test": "data"},
                headers={"X-Event-Key": "repo:push"},
            )

            assert response.status_code == 200
            mock_get_provider.assert_called()
            assert mock_get_provider.call_args[0][0] == "bitbucket"

    @pytest.mark.parametrize(
        ("provider_name", "header_key", "header_value"),
        [
            ("github", "X-GitHub-Event", "push"),
            ("gitlab", "X-Gitlab-Event", "Push Hook"),
            ("gitea", "X-Gitea-Event", "push"),
            ("bitbucket", "X-Event-Key", "repo:push"),
        ],
    )
    def test_all_providers_route_push_to_deployment(
        self,
        webhook_client,
        test_db,
        provider_name,
        header_key,
        header_value,
        tmp_path,
        monkeypatch,
    ):
        """All four providers route push events through the same deployment path."""
        monkeypatch.setenv("FRAISIER_GIT_PROVIDER", provider_name)

        @contextmanager
        def tmp_lock(fraise_name):
            from fraisier.locking import file_deployment_lock as real_lock

            with real_lock(fraise_name, lock_dir=tmp_path) as path:
                yield path

        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_get_config,
            patch("fraisier.webhook.deployment_lock", side_effect=tmp_lock),
        ):
            self._mock_provider_push(provider_name, mock_get_provider)

            mock_config = MagicMock()
            mock_config.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                    "app_path": "/tmp/api",
                }
            ]
            mock_config._config = {"git": {}}
            mock_get_config.return_value = mock_config

            response = webhook_client.post(
                "/webhook",
                json={"ref": "refs/heads/main"},
                headers={
                    header_key: header_value,
                    "X-GitHub-Delivery": "test-multi-provider-001",
                },
            )

            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "deployment_triggered"
            assert data["provider"] == provider_name
            assert data["fraise"] == "my_api"

            # Verify event was recorded in DB with correct provider
            webhooks = test_db.get_recent_webhooks(limit=1)
            assert webhooks[0]["git_provider"] == provider_name

    @pytest.mark.parametrize(
        "provider_name",
        ["github", "gitlab", "gitea", "bitbucket"],
    )
    def test_all_providers_use_same_process_webhook_event(self, provider_name):
        """All providers route through process_webhook_event."""
        event = WebhookEvent(
            provider=provider_name,
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
            is_ping=False,
        )

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                }
            ]
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = BackgroundTasks()
            result = process_webhook_event(event, background_tasks, webhook_id=1)

            assert result["status"] == "deployment_triggered"
            assert result["provider"] == provider_name


class TestPublicStatusEndpoint:
    """Tests for GET /api/status/{fraise_name} — public, safe fields only."""

    def test_returns_safe_fields_only(self, webhook_client):
        """Public endpoint returns only safe fields."""
        status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="success",
            version="1.2.3",
            commit_sha="abc123def456",
            started_at="2026-03-23T10:00:00Z",
            finished_at="2026-03-23T10:01:00Z",
            error_message=None,
            migration_report={"applied": ["001_init"]},
        )

        with patch("fraisier.webhook.read_status", return_value=status):
            response = webhook_client.get("/api/status/my_api")

        assert response.status_code == 200
        data = response.json()
        assert data["state"] == "success"
        assert data["version"] == "1.2.3"
        assert data["commit_sha"] == "abc123def456"
        assert data["environment"] == "production"
        # Sensitive fields must NOT be present
        assert "error_message" not in data
        assert "migration_report" not in data
        assert "last_error" not in data
        assert "started_at" not in data
        assert "finished_at" not in data

    def test_unknown_fraise_returns_404(self, webhook_client):
        """Unknown fraise name returns 404."""
        with patch("fraisier.webhook.read_status", return_value=None):
            response = webhook_client.get("/api/status/nonexistent")

        assert response.status_code == 404

    def test_idle_status(self, webhook_client):
        """Idle fraise returns idle state with null version."""
        status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="idle",
        )

        with patch("fraisier.webhook.read_status", return_value=status):
            response = webhook_client.get("/api/status/my_api")

        assert response.status_code == 200
        data = response.json()
        assert data["state"] == "idle"
        assert data["version"] is None


class TestAuthenticatedDetailsEndpoint:
    """Tests for GET /api/status/{fraise_name}/details — requires X-Deployment-Token."""

    _SECRET = "a" * 32  # Minimum length for webhook secret

    def test_valid_token_returns_full_details_on_failure(self, webhook_client):
        """Authenticated details endpoint returns error_message and migration_report."""
        status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="failed",
            version="1.2.3",
            commit_sha="abc123def456",
            error_message="Migration 003 failed: column already exists",
            migration_report={"failed": "003_add_column", "applied": ["001", "002"]},
        )

        with (
            patch("fraisier.webhook.read_status", return_value=status),
            patch.dict(os.environ, {"FRAISIER_WEBHOOK_SECRET": self._SECRET}),
        ):
            response = webhook_client.get(
                "/api/status/my_api/details",
                headers={"X-Deployment-Token": self._SECRET},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["state"] == "failed"
        assert data["error_message"] == "Migration 003 failed: column already exists"
        assert data["migration_report"]["failed"] == "003_add_column"
        assert data["version"] == "1.2.3"
        assert data["commit_sha"] == "abc123def456"
        assert data["environment"] == "production"

    def test_missing_token_returns_403(self, webhook_client):
        """Missing X-Deployment-Token header returns 403."""
        status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="failed",
            error_message="something broke",
        )

        with (
            patch("fraisier.webhook.read_status", return_value=status),
            patch.dict(os.environ, {"FRAISIER_WEBHOOK_SECRET": self._SECRET}),
        ):
            response = webhook_client.get("/api/status/my_api/details")

        assert response.status_code == 403

    def test_invalid_token_returns_403(self, webhook_client):
        """Wrong X-Deployment-Token returns 403."""
        status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="failed",
            error_message="something broke",
        )

        with (
            patch("fraisier.webhook.read_status", return_value=status),
            patch.dict(os.environ, {"FRAISIER_WEBHOOK_SECRET": self._SECRET}),
        ):
            response = webhook_client.get(
                "/api/status/my_api/details",
                headers={"X-Deployment-Token": "wrong-secret-that-is-long-enough!!"},
            )

        assert response.status_code == 403

    def test_non_failed_status_returns_no_failure(self, webhook_client):
        """Details endpoint on a non-failed deployment returns 'no failure' message."""
        status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="success",
            version="1.2.3",
            commit_sha="abc123def456",
        )

        with (
            patch("fraisier.webhook.read_status", return_value=status),
            patch.dict(os.environ, {"FRAISIER_WEBHOOK_SECRET": self._SECRET}),
        ):
            response = webhook_client.get(
                "/api/status/my_api/details",
                headers={"X-Deployment-Token": self._SECRET},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["state"] == "success"
        assert "no failure" in data["message"].lower()

    def test_unknown_fraise_returns_404(self, webhook_client):
        """Unknown fraise returns 404 even with valid token."""
        with (
            patch("fraisier.webhook.read_status", return_value=None),
            patch.dict(os.environ, {"FRAISIER_WEBHOOK_SECRET": self._SECRET}),
        ):
            response = webhook_client.get(
                "/api/status/nonexistent/details",
                headers={"X-Deployment-Token": self._SECRET},
            )

        assert response.status_code == 404


class TestWebhookIntegration:
    """Integration tests for webhook handling."""

    def test_full_webhook_flow_github_push(self, webhook_client, test_db):
        """Test complete flow: webhook → parse → record → deploy."""
        with (
            patch("fraisier.webhook.get_provider") as mock_get_provider,
            patch("fraisier.webhook.get_config") as mock_get_config,
        ):
            # Setup provider mock
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_provider.parse_webhook_event.return_value = WebhookEvent(
                provider="github",
                event_type="push",
                branch="main",
                commit_sha="abc123def456",
                sender="developer",
                is_push=True,
                is_ping=False,
            )
            mock_get_provider.return_value = mock_provider

            # Setup config mock (no fraise configured for this branch)
            mock_config = MagicMock()
            mock_config.get_fraises_for_branch.return_value = []
            mock_get_config.return_value = mock_config

            payload = {
                "ref": "refs/heads/main",
                "repository": {"name": "test-repo"},
                "pusher": {"name": "developer"},
            }

            response = webhook_client.post(
                "/webhook",
                json=payload,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "test-full-flow-001",
                },
            )

            # Should complete successfully
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "ignored"  # No fraise configured

            # Verify event was recorded
            webhooks = test_db.get_recent_webhooks(limit=1)
            assert len(webhooks) > 0
            assert webhooks[0]["event_type"] == "push"
            assert webhooks[0]["provider"] == "github"
            assert webhooks[0]["processed"] == 0  # Not linked (no deployment)


class TestHeaderNormalization:
    """Headers must be case-insensitive — .title() breaks X-GitHub-Event (#7)."""

    def test_github_event_detected_from_lowercase_headers(self, test_db):
        """FastAPI lowercases headers; GitHub event must still be detected."""
        event = WebhookEvent(
            provider="github",
            event_type="push",
            branch="main",
            commit_sha="abc123",
            sender="dev",
            is_push=True,
        )

        with patch("fraisier.webhook.get_config") as mock_config:
            mock_config_obj = MagicMock()
            mock_config_obj.get_fraises_for_branch.return_value = [
                {
                    "fraise_name": "my_api",
                    "environment": "production",
                    "type": "api",
                }
            ]
            mock_config.return_value = mock_config_obj

            from fastapi import BackgroundTasks

            background_tasks = MagicMock(spec=BackgroundTasks)

            result = process_webhook_event(event, background_tasks, webhook_id=1)

        # Must NOT be "ignored" with event="unknown"
        assert result["status"] == "deployment_triggered"

    def test_github_signature_verified_with_lowercase_headers(self):
        """Signature verification works with lowercase header keys."""
        import hashlib
        import hmac as hmac_mod

        from fraisier.git.github import GitHub

        secret = b"test-secret"
        payload = b'{"test": "data"}'
        sig = "sha256=" + hmac_mod.new(secret, payload, hashlib.sha256).hexdigest()

        provider = GitHub({"webhook_secret": "test-secret"})

        # Simulate FastAPI lowercase headers
        headers = {"x-hub-signature-256": sig}
        assert provider.verify_webhook_signature(payload, headers) is True


class TestStructuredErrorResponses:
    """Tests for structured JSON error responses."""

    def test_invalid_signature_returns_structured_error(
        self, webhook_client, sample_webhook_payload
    ):
        """401 returns JSON with error_type, message, and recovery_hint."""
        response = webhook_client.post(
            "/webhook",
            json=sample_webhook_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": "sha256=invalid",
            },
        )
        assert response.status_code == 401
        data = response.json()
        assert "error_type" in data
        assert "message" in data
        assert "recovery_hint" in data
        assert data["error_type"] == "authentication_error"

    def test_malformed_json_returns_structured_error(self, webhook_client):
        """400 for bad JSON returns structured error."""
        with patch("fraisier.webhook.get_provider") as mock_get_provider:
            mock_provider = MagicMock()
            mock_provider.verify_webhook_signature.return_value = True
            mock_get_provider.return_value = mock_provider

            response = webhook_client.post(
                "/webhook",
                content=b"not json",
                headers={"X-GitHub-Event": "push"},
            )
        assert response.status_code == 400
        data = response.json()
        assert "error_type" in data
        assert "message" in data
        assert data["error_type"] == "validation_error"

    def test_unknown_provider_returns_structured_error(
        self, webhook_client, sample_webhook_payload, monkeypatch
    ):
        """400 for an unknown configured provider returns structured error."""
        monkeypatch.setenv("FRAISIER_GIT_PROVIDER", "unknown")
        response = webhook_client.post(
            "/webhook",
            json=sample_webhook_payload,
        )
        assert response.status_code == 400
        data = response.json()
        assert "error_type" in data
        assert data["error_type"] == "validation_error"

    def test_status_404_returns_structured_error(self, webhook_client):
        """404 for unknown fraise returns structured error."""
        with patch("fraisier.webhook.read_status", return_value=None):
            response = webhook_client.get("/api/status/nonexistent")

        assert response.status_code == 404
        data = response.json()
        assert "error_type" in data
        assert "message" in data
        assert data["error_type"] == "not_found"

    def test_details_403_returns_structured_error(self, webhook_client):
        """403 for bad token returns structured error."""
        valid_secret = "a" * 32
        status = DeploymentStatusFile(
            fraise_name="my_api",
            environment="production",
            state="failed",
        )

        with (
            patch("fraisier.webhook.read_status", return_value=status),
            patch.dict(os.environ, {"FRAISIER_WEBHOOK_SECRET": valid_secret}),
        ):
            response = webhook_client.get(
                "/api/status/my_api/details",
                headers={"X-Deployment-Token": "wrong-token-that-is-long-enough!!!"},
            )

        assert response.status_code == 403
        data = response.json()
        assert "error_type" in data
        assert data["error_type"] == "authentication_error"
        assert "recovery_hint" in data
