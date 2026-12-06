"""What the webhook refuses before any deploy: wrong repository, oversized
bodies, unauthenticated listings, and the rate limiter's notion of a client."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

from fraisier import webhook_rate_limit
from fraisier.git import WebhookEvent
from fraisier.webhook import _clone_url_repository, _dispatch_deployment, app

SECRET = "a-webhook-secret-for-the-hardening-tests"


def _push(repository: str | None) -> WebhookEvent:
    return WebhookEvent(
        provider="github",
        event_type="push",
        branch="main",
        commit_sha="abc123",
        sender="dev",
        repository=repository,
        is_push=True,
    )


def _config(clone_url: str | None) -> MagicMock:
    fraise: dict = {
        "fraise_name": "my_api",
        "environment": "production",
        "type": "api",
        "app_path": "/tmp/api",
    }
    if clone_url is not None:
        fraise["clone_url"] = clone_url
    config = MagicMock()
    config.get_fraises_for_branch.return_value = [fraise]
    config._config = {"git": {}}
    return config


class TestRepositoryMatch:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://github.com/org/my-api.git", "org/my-api"),
            ("https://github.com/org/my-api", "org/my-api"),
            ("git@github.com:org/my-api.git", "org/my-api"),
            ("ssh://git@gitlab.example:2222/grp/sub/my-api.git", "grp/sub/my-api"),
            ("/srv/git/my-api.git", None),
            ("file:///srv/git/my-api.git", None),
        ],
    )
    def test_clone_url_names_its_repository(self, url, expected):
        assert _clone_url_repository(url) == expected

    def test_a_push_from_another_repository_deploys_nothing(self, tmp_path):
        tasks = BackgroundTasks()
        with patch("fraisier.webhook._get_lock_dir", return_value=tmp_path):
            result = _dispatch_deployment(
                _push("someone/else"),
                tasks,
                1,
                _config("https://github.com/org/my-api.git"),
            )
        assert result["status"] == "ignored"
        assert "repository" in result["reason"]
        assert tasks.tasks == []

    def test_a_push_naming_no_repository_deploys_nothing(self, tmp_path):
        tasks = BackgroundTasks()
        with patch("fraisier.webhook._get_lock_dir", return_value=tmp_path):
            result = _dispatch_deployment(
                _push(None), tasks, 1, _config("git@github.com:org/my-api.git")
            )
        assert result["status"] == "ignored"
        assert tasks.tasks == []

    @pytest.mark.parametrize(
        ("repository", "clone_url"),
        [
            ("org/my-api", "https://github.com/org/my-api.git"),
            ("Org/My-Api", "git@github.com:org/my-api.git"),
            ("anything/at-all", None),
            ("anything/at-all", "/srv/git/my-api.git"),
        ],
    )
    def test_the_configured_repository_deploys(self, tmp_path, repository, clone_url):
        tasks = BackgroundTasks()
        with patch("fraisier.webhook._get_lock_dir", return_value=tmp_path):
            result = _dispatch_deployment(
                _push(repository), tasks, 1, _config(clone_url)
            )
        assert result["status"] == "deployment_triggered"
        assert len(tasks.tasks) == 1


class TestListFraisesNeedsAToken:
    def test_without_a_token_it_is_refused(self, sample_config):
        with (
            patch("fraisier.webhook.get_config", return_value=sample_config),
            patch("fraisier.webhook._collect_webhook_secrets", return_value=[SECRET]),
        ):
            response = TestClient(app).get("/fraises")
        assert response.status_code == 403

    def test_with_the_token_it_lists(self, sample_config):
        with (
            patch("fraisier.webhook.get_config", return_value=sample_config),
            patch("fraisier.webhook._collect_webhook_secrets", return_value=[SECRET]),
        ):
            response = TestClient(app).get(
                "/fraises", headers={"X-Deployment-Token": SECRET}
            )
        assert response.status_code == 200
        assert response.json()["fraises"]


class TestBodySizeCap:
    def test_a_body_past_the_cap_is_refused_before_verification(self, monkeypatch):
        monkeypatch.setenv("FRAISIER_WEBHOOK_MAX_BODY_BYTES", "100")
        with patch("fraisier.webhook._verify_signature") as verify:
            response = TestClient(app).post(
                "/webhook",
                content=b"{" + b" " * 200 + b"}",
                headers={"Content-Type": "application/json"},
            )
        assert response.status_code == 413
        verify.assert_not_called()

    def test_a_chunked_body_past_the_cap_is_refused(self, monkeypatch):
        monkeypatch.setenv("FRAISIER_WEBHOOK_MAX_BODY_BYTES", "100")

        def chunks():
            for _ in range(10):
                yield b" " * 50

        with patch("fraisier.webhook._verify_signature") as verify:
            response = TestClient(app).post("/webhook", content=chunks())
        assert response.status_code == 413
        verify.assert_not_called()


class TestClientIdentity:
    def test_a_trusted_proxy_forwards_one_bucket_per_client(self, monkeypatch):
        monkeypatch.setattr(webhook_rate_limit, "_TRUSTED_PROXIES", {"testclient"})
        monkeypatch.setattr(webhook_rate_limit, "_RATE_LIMIT", 2)
        client = TestClient(app)
        with patch(
            "fraisier.webhook._verify_signature",
            side_effect=AssertionError("stop after the rate limiter"),
        ):

            def status(ip: str) -> int:
                try:
                    return client.post(
                        "/webhook", content=b"{}", headers={"X-Real-IP": ip}
                    ).status_code
                except AssertionError:
                    return 0  # Got past the limiter.

            assert [status("192.0.2.1") for _ in range(3)] == [0, 0, 429]
            assert status("192.0.2.2") == 0

    def test_forwarded_for_is_read_from_the_right(self):
        ip = webhook_rate_limit.get_client_ip(
            "10.0.0.1",
            headers={"x-forwarded-for": "203.0.113.9, 198.51.100.7, 10.0.0.2"},
            trusted_proxies={"10.0.0.1", "10.0.0.2"},
        )
        assert ip == "198.51.100.7"

    def test_an_untrusted_peer_is_its_own_client(self):
        ip = webhook_rate_limit.get_client_ip(
            "198.51.100.7",
            headers={"x-real-ip": "203.0.113.9"},
            trusted_proxies={"10.0.0.1"},
        )
        assert ip == "198.51.100.7"


class TestRateLimitSetting:
    def test_the_documented_variable_sets_the_limit(self, monkeypatch):
        monkeypatch.setenv("FRAISIER_WEBHOOK_RATE_LIMIT", "7")
        monkeypatch.setenv("FRAISIER_RATE_LIMIT", "3")
        assert webhook_rate_limit.configured_rate_limit() == 7

    def test_the_old_variable_is_still_read(self, monkeypatch):
        monkeypatch.delenv("FRAISIER_WEBHOOK_RATE_LIMIT", raising=False)
        monkeypatch.setenv("FRAISIER_RATE_LIMIT", "3")
        assert webhook_rate_limit.configured_rate_limit() == 3
