"""The positive allowlist a unit must pass before root installs it (#433).

Every refusal names the rule that refused it, so a validator that refuses for
the wrong reason (or for every reason) fails here rather than passing a table
of "refused" assertions vacuously. ``TestKnownGood`` is the other half of that
guard: a validator that refuses everything fails it.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace

import pytest

from fraisier.root_policy import RootPolicy, UnitGrant
from fraisier.unit_validator import (
    Refusal,
    _logical_lines,
    check_app_unit_name,
    check_scaffold_unit_name,
    unit_directives,
    validate_unit,
)

POLICY = RootPolicy(
    project="demo",
    scaffold_dir="/var/lib/fraisier/demo/scaffold",
    users=frozenset({"deploy", "www-data", "postgres"}),
    groups=frozenset({"deploy", "www-data", "postgres"}),
    exec_prefixes=(
        "/home/deploy/.local/bin/",
        "/srv/app/",
        "/bin/sh",
        "/usr/bin/psql",
    ),
    read_paths=frozenset({"/etc/demo/app.env", "/etc/demo/credentials/pg"}),
    directories=frozenset({"app", "fraisier"}),
    units={
        "app.service": UnitGrant(source="systemd/app.service", action="plain"),
        "prune.timer": UnitGrant(source="systemd/prune.timer", action="timer"),
    },
    operator_only={
        "/etc/systemd/system/fraisier-demo-systemctl-helper.service": (
            "systemd/fraisier-demo-systemctl-helper.service"
        ),
        "/etc/sudoers.d/demo": "sudoers",
    },
)

GOOD_SERVICE = """\
[Unit]
Description=demo app
After=network.target postgresql.service
Requires=fraisier-demo.socket

[Service]
Type=exec
User=www-data
Group=www-data
WorkingDirectory=/srv/app
ExecStartPre=/bin/sh -c 'echo hi > /run/app/x'
ExecStart=/srv/app/.venv/bin/uvicorn app:app --port 8000
ExecReload=-/home/deploy/.local/bin/fraisier reload
Restart=on-failure
RestartSec=5
MemoryMax=1G
RuntimeDirectory=app
LogsDirectory=app
LogsDirectoryMode=0750
EnvironmentFile=-/etc/demo/app.env
LoadCredential=pg:/etc/demo/credentials/pg
Environment=PYTHONDONTWRITEBYTECODE=1
Environment="A=1" "B=two words"
StandardInput=null
StandardOutput=journal
NoNewPrivileges=true
ProtectSystem=strict
SystemCallFilter=~@privileged @mount
ReadWritePaths=/srv/app

[Install]
WantedBy=multi-user.target
"""

GOOD_TIMER = """\
[Unit]
Description=prune

[Timer]
OnCalendar=daily
Persistent=true
Unit=prune.service

[Install]
WantedBy=timers.target
"""


def _rules(refusals: list[Refusal]) -> set[str]:
    return {r.rule for r in refusals}


def _with(line: str, *, drop: str | None = None) -> str:
    """GOOD_SERVICE with *line* added to [Service] (and *drop* removed)."""
    text = GOOD_SERVICE
    if drop is not None:
        assert text.count(drop) == 1, f"mutation anchor {drop!r} is not unique"
        text = text.replace(drop, "")
    anchor = "Restart=on-failure\n"
    assert text.count(anchor) == 1
    return text.replace(anchor, f"{anchor}{line}\n")


class TestKnownGood:
    def test_a_good_service_passes(self):
        assert validate_unit("app.service", GOOD_SERVICE, POLICY) == []

    def test_a_good_timer_passes(self):
        assert validate_unit("prune.timer", GOOD_TIMER, POLICY) == []

    def test_a_comment_inside_a_continued_line_is_dropped(self):
        # Kept, the comment would join the value and set PYTHONPATH.
        text = _with("Environment=A=1 \\\n# PYTHONPATH=/x\n  B=2")
        assert validate_unit("app.service", text, POLICY) == []

    def test_continuation_lines_and_comments_are_read_as_systemd_reads_them(self):
        text = _with(
            "# a comment\n; another\nExecStartPost=/srv/app/bin/x \\\n  --flag"
        )
        assert validate_unit("app.service", text, POLICY) == []


class TestIdentity:
    @pytest.mark.parametrize("value", ["root", "0", "00"])
    def test_root_user_is_refused_even_if_the_policy_lists_it(self, value):
        policy = replace(POLICY, users=POLICY.users | {value})
        text = GOOD_SERVICE.replace("User=www-data", f"User={value}")
        assert _rules(validate_unit("app.service", text, policy)) == {"user"}

    def test_no_user_is_refused(self):
        text = GOOD_SERVICE.replace("User=www-data\n", "")
        assert _rules(validate_unit("app.service", text, POLICY)) == {"user"}

    def test_an_empty_user_after_a_good_one_is_refused(self):
        # systemd reads the last assignment, and an empty one resets to root.
        assert _rules(validate_unit("app.service", _with("User="), POLICY)) == {"user"}

    def test_a_user_outside_the_policy_is_refused(self):
        text = GOOD_SERVICE.replace("User=www-data", "User=mallory")
        assert _rules(validate_unit("app.service", text, POLICY)) == {"user"}

    def test_an_instance_specifier_user_is_refused(self):
        text = GOOD_SERVICE.replace("User=www-data", "User=%i")
        assert _rules(validate_unit("app@.service", text, POLICY)) == {"user"}

    @pytest.mark.parametrize("value", ["root", "0"])
    def test_root_group_is_refused_even_if_the_policy_lists_it(self, value):
        policy = replace(POLICY, groups=POLICY.groups | {value})
        text = GOOD_SERVICE.replace("Group=www-data", f"Group={value}")
        assert _rules(validate_unit("app.service", text, policy)) == {"group"}

    @pytest.mark.parametrize("value", ["root", "0", "wheel", ""])
    def test_a_bad_group_is_refused(self, value):
        text = GOOD_SERVICE.replace("Group=www-data", f"Group={value}")
        assert _rules(validate_unit("app.service", text, POLICY)) == {"group"}

    def test_the_app_unit_from_service_user_root_is_refused(self):
        # Path 9: what service.j2 renders for `service: {user: root}`.
        text = GOOD_SERVICE.replace(
            "User=www-data\nGroup=www-data", "User=root\nGroup=root"
        )
        assert _rules(validate_unit("app.service", text, POLICY)) == {"user", "group"}


class TestExec:
    @pytest.mark.parametrize("prefix", ["+", "!", "!!", "-+", "@!", "|"])
    def test_a_privileged_prefix_is_refused_with_a_good_user(self, prefix):
        text = _with(f"ExecStartPre={prefix}/bin/sh -c true")
        assert _rules(validate_unit("app.service", text, POLICY)) == {"exec-prefix"}

    @pytest.mark.parametrize(
        "command",
        [
            "/usr/bin/sudo -u root id",
            "/tmp/x",
            "/srv/app/../usr/bin/sudo",
            "/srv/appx/bin/run",
            "relative/bin",
            "%h/bin/run",
            "/bin/shx",
            "/srv/app/%i/run",
            "/srv/app/$X/run",
        ],
    )
    def test_an_executable_outside_the_prefixes_is_refused(self, command):
        text = _with(f"ExecStartPost={command}")
        assert _rules(validate_unit("app.service", text, POLICY)) == {"exec-path"}

    @pytest.mark.parametrize(
        "key",
        [
            "ExecStart",
            "ExecStartPre",
            "ExecStartPost",
            "ExecReload",
            "ExecStop",
            "ExecStopPost",
            "ExecCondition",
        ],
    )
    def test_every_exec_key_is_judged(self, key):
        text = _with(f"{key}=/tmp/x")
        assert _rules(validate_unit("app.service", text, POLICY)) == {"exec-path"}

    def test_a_relative_executable_is_refused_even_if_the_policy_grants_it(self):
        policy = replace(POLICY, exec_prefixes=("bin/",))
        text = "[Service]\nUser=www-data\nExecStart=bin/x\n"
        assert _rules(validate_unit("app.service", text, policy)) == {"exec-path"}

    def test_an_exec_reset_is_allowed(self):
        assert validate_unit("app.service", _with("ExecStartPost="), POLICY) == []

    def test_a_quoted_executable_is_judged_unquoted(self):
        text = _with('ExecStartPost="/tmp/x" arg')
        assert _rules(validate_unit("app.service", text, POLICY)) == {"exec-path"}


class TestRefusedDirectives:
    @pytest.mark.parametrize(
        "line",
        [
            "DynamicUser=yes",
            "PermissionsStartOnly=yes",
            "SupplementaryGroups=docker",
            "AmbientCapabilities=CAP_SYS_ADMIN",
            "CapabilityBoundingSet=CAP_SYS_ADMIN",
            "LoadCredentialEncrypted=x:/etc/shadow",
            "SetCredential=x:y",
            "ImportCredential=x",
            "BindPaths=/etc/shadow:/srv/app/shadow",
            "BindReadOnlyPaths=/root",
            "RootDirectory=/srv/app/root",
            "RootImage=/srv/app/img.raw",
            "PAMName=login",
            "TTYPath=/dev/tty1",
            "StandardInputText=x",
            "FrobnicateEverything=yes",
        ],
    )
    def test_a_directive_off_the_allowlist_is_refused(self, line):
        assert _rules(validate_unit("app.service", _with(line), POLICY)) == {
            "directive"
        }

    def test_a_directive_in_the_wrong_section_is_refused(self):
        text = GOOD_SERVICE.replace("[Unit]\n", "[Unit]\nUser=www-data\n", 1)
        assert _rules(validate_unit("app.service", text, POLICY)) == {"directive"}

    def test_an_alias_in_install_is_refused(self):
        text = GOOD_SERVICE + "Alias=ssh.service\n"
        assert _rules(validate_unit("app.service", text, POLICY)) == {"directive"}


class TestReadPaths:
    @pytest.mark.parametrize(
        "line",
        [
            "LoadCredential=x:/etc/shadow",
            "LoadCredential=x",
            "EnvironmentFile=/etc/shadow",
            "EnvironmentFile=-/etc/demo/other.env",
        ],
    )
    def test_a_path_root_would_read_must_be_in_the_policy(self, line):
        assert _rules(validate_unit("app.service", _with(line), POLICY)) == {
            "read-path"
        }


class TestEnvironment:
    @pytest.mark.parametrize(
        "line",
        [
            "Environment=LD_PRELOAD=/srv/app/evil.so",
            "Environment=LD_LIBRARY_PATH=/srv/app",
            'Environment="A=1" "PYTHONPATH=/srv/app"',
            "Environment=PYTHONSTARTUP=/srv/app/x.py",
            "Environment=PYTHONHOME=/srv/app",
        ],
    )
    def test_a_loader_variable_is_refused(self, line):
        rules = _rules(validate_unit("app.service", _with(line), POLICY))
        assert rules == {"environment"}


class TestStdio:
    @pytest.mark.parametrize(
        "line",
        [
            "StandardOutput=file:/etc/cron.d/x",
            "StandardOutput=append:/etc/sudoers.d/x",
            "StandardError=truncate:/etc/passwd",
            "StandardInput=file:/etc/shadow",
            "StandardInput=tty",
        ],
    )
    def test_root_never_opens_a_path_for_the_unit(self, line):
        assert _rules(validate_unit("app.service", _with(line), POLICY)) == {"stdio"}


class TestDirectories:
    @pytest.mark.parametrize(
        "line",
        ["LogsDirectory=nginx", "RuntimeDirectory=sudo", "StateDirectory=../etc"],
    )
    def test_a_directory_root_would_chown_must_be_in_the_policy(self, line):
        assert _rules(validate_unit("app.service", _with(line), POLICY)) == {
            "directory"
        }


class TestSyntax:
    @pytest.mark.parametrize(
        "text",
        [
            "User=www-data\n[Service]\n",
            ".include /etc/x\n",
            "[Service]\nnot a directive\n",
            "[Service]\nUser www=x\n",
            "[Service]\nExecStart=/srv/app/x \\",
            "[Service]\nUser=www-\x00data\n",
        ],
    )
    def test_what_systemd_would_read_differently_is_refused(self, text):
        assert "syntax" in _rules(validate_unit("app.service", text, POLICY))

    @pytest.mark.parametrize("line", ["Requires=../../etc/x", "OnFailure=a/b.service"])
    def test_a_dependency_must_name_a_unit(self, line):
        text = GOOD_SERVICE.replace("[Unit]\n", f"[Unit]\n{line}\n", 1)
        assert _rules(validate_unit("app.service", text, POLICY)) == {"syntax"}

    def test_a_timer_must_activate_a_unit_by_name(self):
        text = GOOD_TIMER.replace("Unit=prune.service", "Unit=/etc/x")
        assert _rules(validate_unit("prune.timer", text, POLICY)) == {"syntax"}

    def test_an_unknown_section_is_refused(self):
        text = GOOD_SERVICE + "[Socket]\nListenStream=/etc/x\n"
        assert _rules(validate_unit("app.service", text, POLICY)) == {"section"}

    def test_a_timer_may_not_carry_a_service_section(self):
        text = GOOD_TIMER + "[Service]\nUser=www-data\n"
        assert _rules(validate_unit("prune.timer", text, POLICY)) == {"section"}

    def test_a_value_refusal_names_the_line(self):
        text = GOOD_SERVICE.replace("User=www-data", "User=mallory")
        [refusal] = validate_unit("app.service", text, POLICY)
        assert refusal.line == text.splitlines().index("User=mallory") + 1

    def test_a_refusal_names_the_line(self):
        [refusal] = validate_unit("app.service", _with("DynamicUser=yes"), POLICY)
        assert refusal.line == GOOD_SERVICE.splitlines().index("Restart=on-failure") + 2
        assert "DynamicUser" in refusal.message


#: A directive behind a line ending in two backslashes: systemd reads it as a
#: line of its own, so it must be judged as one.
HIDDEN_EXEC_PROBE = _with(
    "SyslogIdentifier=foo\\\\\nExecStart=+/bin/sh -c 'id > /tmp/proof'"
)


class TestLineContinuation:
    def test_the_probe_unit_is_refused(self):
        refusals = validate_unit("app.service", HIDDEN_EXEC_PROBE, POLICY)
        assert refusals
        assert "syntax" in _rules(refusals)

    @pytest.mark.parametrize("count", [2, 4, 6])
    def test_an_even_number_of_trailing_backslashes_is_refused(self, count):
        text = _with("SyslogIdentifier=foo" + "\\" * count + "\nNice=5")
        [refusal] = validate_unit("app.service", text, POLICY)
        assert refusal.rule == "syntax"
        assert "even number of backslashes" in refusal.message

    @pytest.mark.parametrize("count", [1, 3, 5])
    def test_an_odd_number_continues_onto_the_next_line(self, count):
        text = "[Service]\nSyslogIdentifier=foo" + "\\" * count + "\nNice=5\n"
        assert unit_directives(text) == [
            ("Service", "SyslogIdentifier", "foo" + "\\" * (count - 1) + " Nice=5")
        ]

    def test_a_continued_privileged_exec_is_judged_as_one_line(self):
        text = _with("ExecStartPost=/srv/app/bin/x \\\n  +/bin/sh")
        assert validate_unit("app.service", text, POLICY) == []

    def test_a_comment_ending_in_a_backslash_continues_nothing(self):
        text = _with("# note \\\nExecStartPost=+/bin/sh")
        assert _rules(validate_unit("app.service", text, POLICY)) == {"exec-prefix"}


class TestActivation:
    """What a unit may start: the project's own units and a few system ones."""

    @pytest.mark.parametrize(
        "line",
        [
            "OnSuccess=poweroff.target",
            "OnFailure=reboot.target",
            "Requires=emergency.target",
            "Wants=network.target rescue.service",
            "BindsTo=sshd.service",
        ],
    )
    def test_a_unit_outside_the_project_is_refused(self, line):
        text = GOOD_SERVICE.replace("[Unit]\n", f"[Unit]\n{line}\n", 1)
        assert _rules(validate_unit("app.service", text, POLICY)) == {"activation"}

    def test_a_timer_may_not_activate_a_system_unit(self):
        text = GOOD_TIMER.replace("Unit=prune.service", "Unit=poweroff.target")
        assert _rules(validate_unit("prune.timer", text, POLICY)) == {"activation"}

    @pytest.mark.parametrize(
        "line", ["WantedBy=halt.target", "RequiredBy=kexec.target"]
    )
    def test_install_may_hook_only_known_targets(self, line):
        text = GOOD_SERVICE.replace("WantedBy=multi-user.target", line)
        assert _rules(validate_unit("app.service", text, POLICY)) == {"activation"}

    @pytest.mark.parametrize(
        "line",
        [
            "Wants=network-online.target",
            "Requires=fraisier-demo-systemctl-helper.service",  # operator-only
            "Requires=fraisier-demo-x-unit-installer.socket",  # project prefix
            "OnFailure=fraisier-demo-backup-alert@%n.service",
            "OnSuccess=prune.timer",  # granted
            "Requires=app.timer",  # its own timer
            "After=poweroff.target",  # ordering only starts nothing
            "PartOf=whatever.service",
        ],
    )
    def test_the_projects_units_and_system_targets_pass(self, line):
        text = GOOD_SERVICE.replace("[Unit]\n", f"[Unit]\n{line}\n", 1)
        assert validate_unit("app.service", text, POLICY) == []

    def test_a_unit_installed_alongside_passes(self):
        text = GOOD_SERVICE.replace("[Unit]\n", "[Unit]\nWants=worker.service\n", 1)
        assert _rules(validate_unit("app.service", text, POLICY)) == {"activation"}
        assert (
            validate_unit("app.service", text, POLICY, own_units={"worker.service"})
            == []
        )

    def test_an_instance_of_an_own_template_passes(self):
        text = GOOD_SERVICE.replace("[Unit]\n", "[Unit]\nOnFailure=alert@%n.service\n")
        assert (
            validate_unit("app.service", text, POLICY, own_units={"alert@.service"})
            == []
        )


_SYSTEMD_ANALYZE = shutil.which("systemd-analyze")

#: Texts on which a parser that gets systemd's continuation rule wrong would
#: disagree with it about whether ``BogusProbeKey`` is a directive.
_DIFFERENTIAL_CASES = {
    **{
        f"{n}-backslashes": "SyslogIdentifier=foo" + "\\" * n + "\nBogusProbeKey=1"
        for n in range(6)
    },
    "comment-inside": "SyslogIdentifier=foo\\\n# c\nBogusProbeKey=1",
    "comment-ends-in-backslash": "# c\\\nBogusProbeKey=1",
    "blank-ends-continuation": "SyslogIdentifier=foo\\\n\nBogusProbeKey=1",
    "escaped-then-continued": "SyslogIdentifier=a\\\\b\\\nBogusProbeKey=1",
    "backslash-space": "SyslogIdentifier=foo\\ \nBogusProbeKey=1",
}


@pytest.mark.skipif(_SYSTEMD_ANALYZE is None, reason="needs systemd-analyze")
@pytest.mark.parametrize("case", sorted(_DIFFERENTIAL_CASES))
def test_continuations_match_systemd_analyze(case, tmp_path):
    """Either the validator refuses the text, or it sees what systemd sees."""
    body = _DIFFERENTIAL_CASES[case]
    text = (
        "[Unit]\nDescription=probe\n\n[Service]\nType=oneshot\n"
        f"ExecStart=/bin/true\n{body}\n"
    )
    unit = tmp_path / "fraisier-continuation-probe.service"
    unit.write_text(text)
    proc = subprocess.run(
        [str(_SYSTEMD_ANALYZE), "verify", "--man=no", str(unit)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    output = proc.stdout + proc.stderr
    systemd_sees_it = "'BogusProbeKey'" in output
    if not systemd_sees_it and proc.returncode != 0:
        reason = f"systemd-analyze verify did not run here: {output.strip()}"
        pytest.skip(reason)  # ty: ignore[too-many-positional-arguments]
    lines = _logical_lines(text)
    if isinstance(lines, Refusal):
        return  # Refused before any reading of it matters.
    we_see_it = any(key == "BogusProbeKey" for _s, key, _v in unit_directives(text))
    assert we_see_it == systemd_sees_it, output


class TestScaffoldUnitName:
    def test_a_granted_name_passes(self):
        assert check_scaffold_unit_name("app.service", POLICY) is None

    @pytest.mark.parametrize(
        "name",
        [
            "other.service",
            "app.mount",
            "app.service.d/x.conf",
            "fraisier-demo-systemctl-helper.service",
        ],
    )
    def test_a_name_the_policy_does_not_grant_is_refused(self, name):
        refusal = check_scaffold_unit_name(name, POLICY)
        assert refusal is not None
        assert refusal.rule == "unit-name"


class TestAppUnitName:
    @pytest.mark.parametrize("name", ["job.service", "job.timer", "kuma@.service"])
    def test_a_service_or_timer_passes(self, name):
        assert check_app_unit_name(name, POLICY) is None

    @pytest.mark.parametrize(
        "name", ["job.mount", "job.socket", "job.path", "job.service.d", "job"]
    )
    def test_any_other_suffix_is_refused(self, name):
        refusal = check_app_unit_name(name, POLICY)
        assert refusal is not None
        assert refusal.rule == "unit-suffix"

    @pytest.mark.parametrize(
        "name", ["fraisier-demo-systemctl-helper.service", "app.service"]
    )
    def test_a_name_fraisier_installs_is_refused(self, name):
        refusal = check_app_unit_name(name, POLICY)
        assert refusal is not None
        assert refusal.rule == "unit-name"
