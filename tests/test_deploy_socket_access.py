"""Who may connect to a deploy socket.

By default only the deploy user: the socket is the deploy user's, mode 0600,
and the daemon checks the connecting process with ``SO_PEERCRED``. A group of
other users (a web application's, say) is allowed only when
``scaffold.deploy_socket_allowed_group`` names it.
"""

from __future__ import annotations

import grp
import os
import pwd
import struct
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from fraisier._peer_creds import PeerCreds, peer_may_deploy
from fraisier.cli import main
from fraisier.config import FraisierConfig
from fraisier.errors import ValidationError
from fraisier.scaffold.renderer import ScaffoldRenderer

if TYPE_CHECKING:
    from pathlib import Path

_YAML = """
name: tp
fraises:
  api:
    type: api
    environments:
      production:
        app_path: /var/www/api
scaffold:
  output_dir: {output}
  deploy_user: deployer
{extra}"""


def _render(tmp_path: Path, extra: str = "") -> tuple[str, str]:
    path = tmp_path / "fraises.yaml"
    path.write_text(_YAML.format(output=tmp_path / "out", extra=extra))
    ScaffoldRenderer(FraisierConfig(path)).render()
    systemd = tmp_path / "out" / "systemd"
    socket_unit = systemd / "fraisier-api-production.socket"
    service_unit = systemd / "fraisier-api-production@.service"
    return socket_unit.read_text(), service_unit.read_text()


class TestTheSocketUnit:
    def test_by_default_only_the_deploy_user_can_connect(self, tmp_path):
        socket_unit, service_unit = _render(tmp_path)

        assert "SocketUser=deployer" in socket_unit
        assert "SocketMode=0600" in socket_unit
        assert "SocketGroup" not in socket_unit
        assert "www-data" not in socket_unit
        assert "--allowed-group" not in service_unit

    def test_a_group_is_allowed_only_when_named(self, tmp_path):
        socket_unit, service_unit = _render(
            tmp_path, "  deploy_socket_allowed_group: www-data\n"
        )

        assert "SocketUser=deployer" in socket_unit
        assert "SocketGroup=www-data" in socket_unit
        assert "SocketMode=0660" in socket_unit
        assert "--allowed-group=www-data" in service_unit

    @pytest.mark.parametrize("key", ["socket_user", "socket_group"])
    def test_the_old_keys_are_refused_with_the_new_name(self, tmp_path, key):
        path = tmp_path / "fraises.yaml"
        path.write_text(
            _YAML.format(output=tmp_path / "out", extra=f"  {key}: www-data\n")
        )
        with pytest.raises(ValidationError, match="deploy_socket_allowed_group"):
            _ = FraisierConfig(path).scaffold

    @pytest.mark.parametrize("value", ['"www data"', '"wheel;x"', "[a]"])
    def test_a_group_must_be_a_group_name(self, tmp_path, value):
        path = tmp_path / "fraises.yaml"
        path.write_text(
            _YAML.format(
                output=tmp_path / "out",
                extra=f"  deploy_socket_allowed_group: {value}\n",
            )
        )
        with pytest.raises(ValidationError, match="must be a group name"):
            _ = FraisierConfig(path).scaffold


def _creds(uid: int, gid: int = 4242) -> PeerCreds:
    return PeerCreds(pid=1, uid=uid, gid=gid)


class TestWhoTheDaemonServes:
    DEPLOY_UID = 1001

    def test_the_deploy_user_and_root(self):
        assert peer_may_deploy(_creds(self.DEPLOY_UID), deploy_uid=self.DEPLOY_UID)
        assert peer_may_deploy(_creds(0), deploy_uid=self.DEPLOY_UID)

    def test_anyone_else_is_refused_without_a_group(self):
        assert not peer_may_deploy(_creds(33, gid=33), deploy_uid=self.DEPLOY_UID)

    def test_the_allowed_groups_members(self):
        group = SimpleNamespace(gr_gid=33, gr_mem=["webapp"])
        with (
            patch("fraisier._peer_creds.grp.getgrnam", return_value=group),
            patch(
                "fraisier._peer_creds.pwd.getpwuid",
                return_value=SimpleNamespace(pw_name="webapp"),
            ),
        ):
            # By its primary group, by membership, and not otherwise.
            assert peer_may_deploy(
                _creds(33, gid=33), deploy_uid=self.DEPLOY_UID, allowed_group="www-data"
            )
            assert peer_may_deploy(
                _creds(500, gid=500),
                deploy_uid=self.DEPLOY_UID,
                allowed_group="www-data",
            )
        stranger = SimpleNamespace(gr_gid=33, gr_mem=[])
        with (
            patch("fraisier._peer_creds.grp.getgrnam", return_value=stranger),
            patch(
                "fraisier._peer_creds.pwd.getpwuid",
                return_value=SimpleNamespace(pw_name="other"),
            ),
        ):
            assert not peer_may_deploy(
                _creds(500, gid=500),
                deploy_uid=self.DEPLOY_UID,
                allowed_group="www-data",
            )

    def test_a_group_that_does_not_exist_allows_no_one_more(self):
        with patch("fraisier._peer_creds.grp.getgrnam", side_effect=KeyError):
            assert not peer_may_deploy(
                _creds(33, gid=33), deploy_uid=self.DEPLOY_UID, allowed_group="nope"
            )


class TestTheDaemonRefusesAStranger:
    def test_a_connection_from_another_user_deploys_nothing(self):
        stranger = struct.pack("iII", 99, os.getuid() + 1, os.getgid() + 1)
        with (
            patch("fraisier.cli._deploy._peer_of_stdin", return_value=stranger),
            patch("fraisier.daemon.execute_deployment_request") as execute,
        ):
            result = CliRunner().invoke(
                main, ["deploy-daemon", "--project=api"], input="{}"
            )

        assert result.exit_code == 1
        assert "rejected" in result.output
        execute.assert_not_called()

    def test_a_connection_from_the_deploy_user_is_read(self):
        same = struct.pack("iII", 99, os.getuid(), os.getgid())
        with patch("fraisier.cli._deploy._peer_of_stdin", return_value=same):
            result = CliRunner().invoke(
                main, ["deploy-daemon", "--project=api"], input=""
            )

        # Past the peer check: refused for its empty input instead.
        assert "No input received" in result.output


def test_the_test_host_has_the_users_it_names():
    """Guards the patched lookups above against a host without these modules."""
    assert grp.getgrgid(os.getgid())
    assert pwd.getpwuid(os.getuid())
