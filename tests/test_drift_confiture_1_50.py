"""What confiture 1.50.0 grades critical, and the gate now fails on unasked.

confiture 1.50.0 (GHSA-x4q3-282j-v3m6) makes drift compare row-level security
and routine security, and grades every difference in a policy ``critical``:

* ``row_security_mismatch`` (new): ``ENABLE`` / ``FORCE ROW LEVEL SECURITY``
  differs from the tree's.
* ``routine_security_mismatch`` (new): ``SECURITY DEFINER`` / ``INVOKER`` or a
  pinned ``search_path`` differs.
* ``object_definition_mismatch`` on a policy: was a warning, or nothing at all
  for ``USING (true)`` in place of a tenant check without a scratch server.
* the same kind for a policy the live server could not plan, because the drift
  role has no ``SELECT`` on its table: critical, failing closed.
* ``extra_object`` for a stray policy at the default ``extra_objects``: was
  ``info``.

None of them is an ``escalate`` row: the two new kinds are critical from their
first release, and the two old ones stay rows for what is still a warning (a
domain, a stray domain under ``extra_objects: all``).

Every payload is the ``migrate validate --check-live-drift`` bytes of the
published 1.50.0 wheel against PostgreSQL 18, never composed:
``.phases/2026-12-07-confiture-1-50-probe/driver.py --wire``. On 1.49.0 each of
these databases passed the gate.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from fraisier.dbops.drift import ESCALATABLE_KINDS, check_schema_drift
from fraisier.post_migrate_check import VALID_ESCALATIONS

FIXTURES = Path(__file__).parent / "fixtures" / "confiture"


def _wire(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"drift-1.50-{name}.json").read_text())


#: fixture -> (the kind, the object) the gate must fail on, unasked.
CRITICAL_UNASKED = {
    "row-security-disabled": ("row_security_mismatch", "public.tb_post"),
    "routine-security-definer": ("routine_security_mismatch", "f_n()"),
    "policy-using-true": ("object_definition_mismatch", "public.tb_post.p_post"),
    "policy-unplanned-no-select": (
        "object_definition_mismatch",
        "public.tb_post.p_post",
    ),
    "stray-policy-declared": ("extra_object", "public.tb_post.p_open"),
}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "db/environments").mkdir(parents=True)
    (tmp_path / "db/environments/production.yaml").write_text(
        "name: production\ndatabase_url: postgresql:///app\ninclude_dirs:\n"
        "  - db/schema\n"
    )
    (tmp_path / "db/schema").mkdir()
    (tmp_path / "db/schema/000.sql").write_text("CREATE TABLE t (id int);\n")
    return tmp_path


def _fake(payload: dict):
    def run(cmd: list[str], **_kwargs: object) -> MagicMock:
        if cmd[1] == "build":
            Path(cmd[cmd.index("--output") + 1]).write_text("CREATE TABLE t ();")
            return MagicMock(
                returncode=0,
                stdout=json.dumps({"success": True, "warnings": [], "duplicates": []}),
                stderr="",
            )
        code = 1 if payload.get("has_critical_drift") else 0
        return MagicMock(returncode=code, stdout=json.dumps(payload), stderr="")

    return run


def _gate(project: Path, payload: dict, **kwargs: Any):
    with patch("subprocess.run") as mock_run:
        mock_run.side_effect = _fake(payload)
        result = check_schema_drift(
            project_dir=project,
            confiture_config=project / "db/environments/production.yaml",
            checks=["live-drift"],
            **kwargs,
        )
    return result, mock_run


@pytest.mark.parametrize("fixture", sorted(CRITICAL_UNASKED))
def test_the_gate_fails_on_it_with_nothing_escalated(
    project: Path, fixture: str
) -> None:
    result, _ = _gate(project, _wire(fixture))

    assert result.ran, result.error
    assert not result.passed, result.summary()
    assert [(i.kind, i.object_name) for i in result.critical] == [
        CRITICAL_UNASKED[fixture]
    ]
    assert result.exit_code == 1


def test_a_stray_policy_fails_under_extra_objects_all_too(project: Path) -> None:
    """``all`` used to make it a warning; from 1.50.0 it is critical either way."""
    result, _ = _gate(project, _wire("stray-policy-declared"), extra_objects="all")

    assert not result.passed
    assert [i.kind for i in result.critical] == ["extra_object"]


def test_an_unplanned_policy_tells_the_operator_what_to_grant(project: Path) -> None:
    """The fix is in confiture's message; the gate's summary must carry it."""
    result, _ = _gate(project, _wire("policy-unplanned-no-select"))

    summary = result.summary()
    assert "permission denied for table tb_post" in summary
    assert "GRANT SELECT ON public.tb_post" in summary
    assert "scratch_url" in summary


@pytest.mark.parametrize("kind", ["row_security_mismatch", "routine_security_mismatch"])
class TestTheNewKindsAreNotEscalatable:
    def test_they_are_not_rows(self, kind: str) -> None:
        assert kind not in ESCALATABLE_KINDS
        assert kind not in VALID_ESCALATIONS

    def test_naming_one_refuses_the_run(self, project: Path, kind: str) -> None:
        result, mock_run = _gate(
            project, _wire("row-security-disabled"), escalate=(kind,)
        )

        assert not result.passed
        assert not result.ran
        assert kind in str(result.error)
        assert mock_run.call_count == 0


@pytest.mark.parametrize("kind", ["object_definition_mismatch", "extra_object"])
def test_the_kinds_that_are_partly_critical_stay_rows(kind: str) -> None:
    """A redefined domain and a stray domain under ``all`` are still warnings."""
    assert kind in ESCALATABLE_KINDS
