"""Post-migration schema-drift gate — does live match the DDL this checkout builds?

A migration can apply cleanly and still leave the database in a shape the code
does not expect.  ``CREATE OR REPLACE FUNCTION`` stores a **PL/pgSQL** body
without resolving what it references, so a DDL file whose function reads a
column the migration never added applies with exit 0; the deploy reports
success and the failure surfaces at that function's next call, minutes or weeks
later, far from the change that caused it.  ``confiture migrate validate
--check-live-drift`` sees it immediately.  This module is the wiring (#395).

**It belongs after ``migrate up``, never before.** ``--check-live-drift`` grades
expected (the DDL files) against actual (live), and rates "in the DDL, not in
live" — ``MISSING_TABLE`` / ``MISSING_COLUMN`` — CRITICAL.  A pending migration
that adds a table or column is, by definition, exactly that, so a pre-migration
gate fails closed on every deploy carrying one.  Measured on one entirely
legitimate pending migration: exit 1 before, exit 0 after.  Only the
post-migration position discriminates between a deploy in progress and a broken
schema.

Five parts of confiture's contract are sharp enough to name:

* ``confiture build`` takes ``--project-dir``/``--env``, ``migrate validate``
  takes **neither** — its ``--env`` resolves ``db/environments/{env}.yaml``
  against the *cwd*, and the deploy worker's cwd is not the checkout.  So the
  build is addressed by project directory and the validate by an **absolute**
  ``-c``, and :func:`_env_for_build` proves the two name the same file.
* **exit 1 is overloaded**: critical drift *and* "schema file not found".  The
  built file's existence is checked here, so a build that produced nothing can
  never be reported as a drifted database.
* the ``--format json`` payload **changes shape with the number of checks
  requested**: one check emits the bare report, two or more wrap them in a
  ``{"version", "status", "checks": {...}}`` envelope.  A reader that knows only
  the bare shape finds ``has_critical_drift`` absent in the envelope and calls a
  drifting database clean — so :func:`_reports` handles both and refuses
  anything else rather than defaulting to "no drift".
* ``build --format json`` **swaps which stream carries what**.  The envelope
  goes to stdout, the schema still to ``--output``, and the human progress
  lines to stderr — so a failed build is explained on *stdout*, and reading
  stderr first yields ``🔨 Building schema for environment: …``.  A build that
  warns and exits 0 says so only in that envelope, which is why the gate reads
  it on both paths and reports it next to the verdict (#401).
* ``--check-signatures`` **scanned ``public`` and nothing else** below confiture
  1.11.0 unless ``--schemas`` said otherwise, and a FraiseQL project keeps its
  routines in ``core``/``app``/``tenant`` — so the bare flag this gate sent until
  #408 could not fire for any project it ships to.  :func:`_routine_schemas`
  derives the list from the built schema, which is the same text the check parses
  its source side from.  From 1.11.0 confiture derives that same set itself and
  uses it as the default; the flag is still sent because this package's floor
  admits every version below that, which makes the derived list a thing that must
  never be *narrower* than confiture's own (#410).
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fraisier.dbops._pgconn import (
    CONFIG_URL_KEYS,
    PgConn,
    config_child_env,
    configured_url,
)
from fraisier.dbops.confiture_contract import (
    envelope_error_actionable,
    envelope_error_code,
    envelope_error_message,
)
from fraisier.dbops.confiture_executable import confiture_executable

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

log = logging.getLogger(__name__)

#: Configured check name → the confiture flag it turns into.  ``--check-body-replay``
#: is deliberately absent: it replays every function body and belongs on a timer,
#: not in the path of a deploy.
CHECK_FLAGS: dict[str, str] = {
    "live-drift": "--check-live-drift",
    "signatures": "--check-signatures",
}

#: Drift kinds confiture grades ``warning``, which a deploy may ask to be fatal
#: (#412).  ``has_critical_drift`` is blind to all of them, so each is exit 0 and
#: passes the gate unless it is named in ``post_migrate_check.escalate``.
#:
#: Measured, not copied from a changelog — every one of these was emitted by a
#: live confiture in ``.phases/2026-09-23-confiture-1-18-probe/``:
#: ``default_mismatch`` on a changed and a dropped column default (1.15.0 and
#: up); ``type_mismatch`` on ``VARCHAR(50)`` → ``VARCHAR(100)`` and
#: ``NUMERIC(10,2)`` → ``NUMERIC(10,4)``; ``nullable_mismatch`` on a dropped
#: ``NOT NULL``.
#:
#: ``missing_index`` on a dropped index is the fourth, and it was measured but
#: unlisted until now: ``escalate: [missing_index]`` was a validation error, so
#: no configuration could make a dropped index fatal.  Measured on 1.26.0 in
#: ``.phases/2026-09-29-confiture-1-26-probe/`` (scenario ``Y_index_dropped``):
#: still ``warning``, still exit 0, unchanged from 1.25.1.
#:
#: ⚠️ From confiture 1.35.0 it is only **partly** a warning (#691/#695): a missing
#: *unique* index, and one the database holds INVALID, is ``critical`` and fails
#: the gate on its own; a plain one stays ``warning``, so the row keeps its
#: meaning for plain indexes.  1.35.0 also compares a materialized view's indexes,
#: which 1.34.0 never reported.  Measured on both published wheels in
#: ``.phases/2026-10-11-confiture-1-35-probe/`` (``O`` to ``T``).  From 1.36.0 the
#: same holds for an index a tree writes on a TVIEW (unique: ``critical``, plain:
#: ``warning``); the indexes pg_tviews creates itself are never compared
#: (``.phases/2026-10-12-confiture-1-36-probe/``, ``X`` and ``Y``).
#:
#: ``tview_option_mismatch`` is the fifth (confiture 1.29.0, measured in
#: ``.phases/2026-10-01-confiture-1-29-probe/`` against pg_tviews 0.1.0-beta.20):
#: ``warning``, exit 0, one item per pinned option (``logged``, ``fillfactor``)
#: the live table does not hold, and nothing when the tree pins no option.  A
#: TVIEW built from its own tree reports no drift at all.  It is admitted because
#: ``logged`` is the difference between a TVIEW a physical restore empties and
#: one it keeps.  ``missing_tview`` is critical and ``extra_tview`` is not
#: reported as a warning, so neither is a row.  Later confitures widen what it
#: compares, never its severity: ``time_refresh`` and ``function_reads`` from
#: 1.34.0, and from 1.35.0 a TVIEW's per-table ``uncascaded_tables``, one item
#: per table, under that subject (pg_tviews#195; from confiture's changelog,
#: not probed here).  So ``escalate: [tview_option_mismatch]`` promotes those too.
#:
#: ``extra_object`` is the sixth (confiture 1.30.0; wire bytes in
#: ``.phases/2026-10-06-python-3-14-floor/wire-extra-object.json``): a stray
#: policy, domain, schema, … the live database holds and the DDL does not.  It
#: is a ``warning`` **only** under ``--extra-objects all``; at the default it is
#: ``info`` (and absent for a kind the DDL never declares), which escalation
#: never reads.  So the kind is escalatable only with ``extra_objects="all"``,
#: and :func:`check_schema_drift` refuses the pairing without it.
#:
#: ⚠️ From confiture 1.50.0 a stray **policy** is not a warning at all: it is
#: ``critical`` at either ``extra_objects`` setting, even on a tree that declares
#: no policy, because a permissive one OR-ed onto a table's own opens every row.
#: Every other stray kind keeps its grade (``warning`` under ``all``, ``info`` at
#: the default), so the row and the refusal both stand.  Measured on the
#: published 1.49.0 and 1.50.0 wheels in
#: ``.phases/2026-12-07-confiture-1-50-probe/`` (``C`` to ``C3``, ``H``, ``H2``).
#:
#: ``view_definition_mismatch`` and ``object_definition_mismatch`` are the
#: seventh and eighth (confiture 1.36.0, #719 and #708), both ``warning``,
#: measured on the published wheel against pg_tviews 0.1.0-beta.27 in
#: ``.phases/2026-10-12-confiture-1-36-probe/`` (``AC`` to ``AK``).  A redefined
#: view or matview is reported **only** at the materialised tier, which
#: ``--check-live-drift`` reaches from the environment's ``scratch_url``; fraisier
#: passes no ``--scratch-url``.  So :func:`check_schema_drift` refuses to escalate
#: it unless that key is set.  A redefined domain or policy is reported at both
#: tiers (a role or ``NOT NULL`` always; an expression only at the materialised
#: one), so it needs no such opt-in.
#:
#: ⚠️ From confiture 1.50.0 ``object_definition_mismatch`` has **two grades**: a
#: redefined policy is ``critical`` (command, roles, permissive/restrictive,
#: ``USING``, ``WITH CHECK``), at both tiers, and fails the gate on its own; a
#: redefined domain is still ``warning``.  So the row keeps its meaning for
#: domains, types and rules.  Without a scratch server confiture now compares a
#: policy's expressions by having the live server plan them (``EXPLAIN``,
#: nothing executed), so ``USING (true)`` in place of a tenant check, which
#: 1.49.0 did not report at all, is critical.  A policy that server cannot plan
#: is critical too, failing closed: that is the drift role lacking ``SELECT`` on
#: the table, and it bites only when the tree spells an expression otherwise
#: than the catalog's deparse (``IN (1, 2)`` against ``= ANY (ARRAY[...])``),
#: since confiture plans only expressions whose parse trees differ.  The item's
#: message says what to do: grant the drift role ``SELECT`` on the table, or set
#: ``scratch_url``.  Measured in ``.phases/2026-12-07-confiture-1-50-probe/``
#: (``B`` to ``B3``, ``E`` to ``E9``, ``F`` to ``F3``).
#:
#: ⚠️ ``missing_constraint`` and ``constraint_mismatch`` are **not** rows here,
#: and their absence is the point.  confiture 1.26.0 grades both ``critical``
#: (confiture#506/#518), so each fails the gate on its own and ``escalate``
#: has nothing left to promote.  Measured on the published artifact rather
#: than read from the changelog — ``driver10.py`` on 1.25.1 and 1.26.0, same
#: tree:
#:
#: ====================  ======================  ==============================
#: scenario              1.25.1                  1.26.0
#: ====================  ======================  ==============================
#: ``X_fk_dropped``      warn, exit 0, passes    critical, exit 1, fails
#: ``C_check_dropped``   warn, exit 0, passes    critical, exit 1, fails
#: ``Z_fk_repointed``    warn, exit 0, passes    critical, exit 1, fails
#: ``Y_index_dropped``   warn, exit 0, passes    warn, exit 0, passes
#: ====================  ======================  ==============================
#:
#: Listing them anyway would make ``escalate`` accept a word that changes
#: nothing.  Leaving them out makes a configuration that names one a
#: validation error, which says the true thing: the deploy already stops.
#:
#: ``row_security_mismatch`` and ``routine_security_mismatch`` (confiture 1.50.0)
#: are not rows for the same reason: both are ``critical`` from their first
#: release.  The first is a table whose ``ENABLE`` / ``FORCE ROW LEVEL
#: SECURITY`` differs from the tree's (every policy on a table with row-level
#: security off is inert); the second a routine that is ``SECURITY DEFINER``
#: where the tree says ``INVOKER``, or the reverse, or that lost or gained a
#: pinned ``search_path``.  A changed body alone is still no finding.  1.49.0
#: reported neither.  Measured in ``.phases/2026-12-07-confiture-1-50-probe/``:
#:
#: ===================================  ====================  ========================
#: scenario                             1.49.0                1.50.0
#: ===================================  ====================  ========================
#: ``D_rls_disabled``                   nothing, passes       critical, exit 1, fails
#: ``D2_force_dropped``                 nothing, passes       critical, exit 1, fails
#: ``G_routine_definer``                nothing, passes       critical, exit 1, fails
#: ``G2_routine_search_path_dropped``   nothing, passes       critical, exit 1, fails
#: ``B_policy_using_true``              nothing, passes       critical, exit 1, fails
#: ``B2_policy_roles``                  warn, exit 0, passes  critical, exit 1, fails
#: ``C_stray_policy`` (default)         info, exit 0, passes  critical, exit 1, fails
#: ``E5_respelled+ro`` (no ``SELECT``)  nothing, passes       critical, exit 1, fails
#: ``F3_domain_notnull``                warn, exit 0, passes  warn, exit 0, passes
#: ===================================  ====================  ========================
#:
#: The list is closed on purpose.  ``escalate`` is validated against it, so a
#: misspelt kind is a configuration error rather than a gate that silently
#: declines to fire — which is the #262 shape, and the one this gate exists to
#: avoid.  A kind confiture adds later is a row here, with a probe behind it.
ESCALATABLE_KINDS: tuple[str, ...] = (
    "missing_index",
    "default_mismatch",
    "type_mismatch",
    "nullable_mismatch",
    "tview_option_mismatch",
    "extra_object",
    "view_definition_mismatch",
    "object_definition_mismatch",
)

#: What ``--extra-objects`` may say (confiture 1.30.0, confiture#596).  At
#: ``declared`` -- confiture's default, and what fraisier sends by not sending
#: the flag -- a stray schema, extension, domain, … is reported only for a kind
#: the DDL declares, and graded ``info``.  At ``all`` every stray object is
#: reported, graded ``warning``.  A stray policy is the exception from confiture
#: 1.50.0: ``critical`` at both, whatever the tree declares.
EXTRA_OBJECTS_MODES: tuple[str, ...] = ("declared", "all")

#: The drift kind confiture reports only at the materialised tier (1.36.0).
_VIEW_REDEFINED = "view_definition_mismatch"

#: ``confiture build --env NAME`` resolves this path under ``--project-dir``.
_ENV_DIR = ("db", "environments")

#: The schema ``--check-signatures`` inspects when it is told nothing, and the
#: one confiture's own parser assigns an unqualified ``CREATE FUNCTION``.
_DEFAULT_SCHEMA = "public"

#: A schema-qualified routine declaration in the built schema.  Looser than
#: confiture's parser on purpose: this decides only *where to look*, so matching
#: a ``CREATE FUNCTION`` inside a quoted body costs one unused schema name,
#: while missing a real declaration costs the check its subject.  The quoted
#: alternative is what keeps that asymmetry honest — a delimited identifier may
#: hold anything, spaces included, and ``\w+`` would stop at the first one and
#: silently derive no schema at all.
_ROUTINE_SCHEMA_RE = re.compile(
    r"""
    CREATE \s+ (?:OR \s+ REPLACE \s+)?
    (?:FUNCTION|PROCEDURE) \s+
    (?P<schema>"[^"]+"|[\w$]+) \s* \.
    """,
    re.IGNORECASE | re.VERBOSE,
)

#: SQL comments, for a second pass over the built schema.  A comment may sit
#: between ``FUNCTION`` and the name it qualifies, where the ``\s+`` above will
#: not follow it — measured against confiture 1.11.0's parser, which reads
#: ``CREATE FUNCTION /* c */ core.fn()`` as declaring ``core`` while the pattern
#: above sees nothing at all.
_SQL_COMMENT_RE = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)


@dataclass(frozen=True)
class DriftItem:
    """One difference between the built schema and the live database."""

    kind: str
    severity: str
    object_name: str
    message: str

    def __str__(self) -> str:
        return f"{self.severity.upper()} {self.kind} {self.object_name}: {self.message}"


@dataclass(frozen=True)
class BuildNote:
    """One thing ``confiture build`` said about the schema it just produced.

    A *note*, not a warning: the channel carries confiture's ``warnings[]``
    — whose ``SEED_003`` is severity ``info`` — its ``duplicates[]``, and
    fraisier's own note when the envelope cannot be read.  A build note is
    never drift and never changes the verdict; it is the sentence that explains
    one.
    """

    code: str
    severity: str
    message: str
    file: str | None = None

    def __str__(self) -> str:
        where = f" [{self.file}]" if self.file else ""
        return f"{self.code}{where}: {self.message}"


@dataclass(frozen=True)
class DriftResult:
    """The gate's verdict.

    ``passed`` is the only thing a caller should branch on.  It is false both
    for real drift and for a gate that could not reach a verdict — a check that
    did not run has not cleared anything, and reporting "no drift detected"
    because confiture was unreachable is the failure mode this gate exists to
    prevent.  ``error`` distinguishes the two for the operator.
    """

    passed: bool
    exit_code: int | None = None
    critical: tuple[DriftItem, ...] = ()
    warnings: tuple[DriftItem, ...] = ()
    error: str | None = None
    checks: tuple[str, ...] = field(default_factory=tuple)
    build_notes: tuple[BuildNote, ...] = ()

    @property
    def ran(self) -> bool:
        """True when confiture produced a verdict, whatever that verdict was."""
        return self.error is None

    def summary(self) -> str:
        """One line for a log, or several when there is drift to name."""
        if self.error is not None:
            return f"post_migrate_check could not run: {self.error}{self._said()}"
        if self.passed:
            note = f" ({len(self.warnings)} warning(s))" if self.warnings else ""
            return f"post_migrate_check: no critical schema drift{note}{self._said()}"
        named = "; ".join(str(item) for item in self.critical)
        return (
            f"post_migrate_check: {len(self.critical)} critical schema drift "
            f"item(s) after migration — {named}{self._said()}"
        )

    def _said(self) -> str:
        """The build's diagnostics, on every branch (#401).

        Including the failed one: a build that stopped is exactly when its
        warnings are worth reading, which is why confiture prints them there
        too.
        """
        if not self.build_notes:
            return ""
        named = "".join(f"\n  {note}" for note in self.build_notes)
        return f"\nthe build that produced the expected schema said:{named}"


def _env_for_build(project_dir: Path, confiture_config: Path) -> str:
    """The ``--env`` name whose file *is* ``confiture_config``.

    ``build`` cannot be pointed at a config path, only at an environment name it
    resolves under ``--project-dir``.  Deriving the name from the config's stem
    is only correct if the round trip lands back on the same file — otherwise
    the gate would compare the live database against *another environment's*
    DDL and report drift that says nothing about this deploy.

    Raises:
        ValueError: the config does not live at
            ``<project_dir>/db/environments/<name>.yaml``.
    """
    config = confiture_config.resolve()
    expected = project_dir.resolve().joinpath(*_ENV_DIR, config.name)
    if config != expected:
        msg = (
            f"post_migrate_check needs a confiture config that `confiture build "
            f"--env` can resolve: expected {expected}, got {config}. Point "
            f"database.confiture_config at db/environments/<env>.yaml, or "
            f"disable the gate."
        )
        raise ValueError(msg)
    return config.stem


def _routine_schemas(expected: Path) -> tuple[str, ...]:
    """The schemas ``--check-signatures`` has to scan for *expected* to be graded.

    ``--schemas`` defaults to ``public``, and a FraiseQL project's routines live
    in ``core``/``app``/``tenant``, so the bare flag this gate used to send could
    not fire for any of them (#408).

    The list is derived rather than configured, from the same built file the
    check is handed as ``--schema``.  That is not a convenience: confiture
    reports a stale overload only for a ``(schema, name)`` the **source**
    declares, so a schema the built schema declares no routine in has nothing
    to contribute, and one it does declare a routine in is exactly where an
    overload the source no longer has can be hiding.  Deriving it from the file
    means the two sides are reading the same text, and adding a schema to the
    tree needs no second edit anywhere.

    ``public`` is always present: it is where an unqualified declaration lands,
    and keeping it means this can only ever widen what the gate looked at.

    **Why this is still sent from confiture 1.11.0 on**, where ``--schemas``
    defaults to the schemas the source declares and this list is therefore
    usually redundant: the floor in ``pyproject.toml`` is ``>=1.0.0``, and every
    version below 1.11.0 defaults to ``public`` alone.  Dropping the flag would
    re-create #408 for anyone on 1.0-1.10.x.  What that costs is a duty: an
    explicit list *overrides* the better default, so it must never be narrower
    than the one confiture would have derived.  Hence the second pass —
    measured, not supposed: a comment between ``FUNCTION`` and the qualified
    name is read by confiture's parser and missed by the pattern here.

    The two passes are **unioned** rather than the stripped text replacing the
    raw.  Stripping comments from SQL with a regex is the kind of thing that
    holds until a routine body contains the token, and a union makes the strip
    monotone: it can add a schema, never remove one.

    Raises:
        OSError: the built schema could not be read.
    """
    text = expected.read_text(encoding="utf-8", errors="replace")
    found = {
        match.group("schema").strip('"').lower()
        for pass_text in (text, _SQL_COMMENT_RE.sub(" ", text))
        for match in _ROUTINE_SCHEMA_RE.finditer(pass_text)
    }
    return tuple(sorted(found | {_DEFAULT_SCHEMA}))


def _connection_target(url: str) -> tuple[str, str, str]:
    """``(address, port, dbname)`` *url* connects to, as libpq reads it.

    The address is ``hostaddr`` when given, since that is where libpq
    connects (the host then only names the server for TLS and
    authentication), else the host. An omitted host is libpq's default socket
    (``""``), an omitted port 5432: no child fraisier starts sees ``PGHOST``
    or ``PGPORT``.

    Raises:
        ValueError: ``PgConn`` refuses *url*.
    """
    conn = PgConn.parse(url)
    address = conn.params.get("hostaddr") or conn.host or ""
    return address, conn.params.get("port", "5432"), conn.dbname


def _declares_scratch_url(confiture_config: Path) -> bool:
    """Whether the environment names a scratch server for confiture to build on.

    ``migrate validate --check-live-drift`` reads the environment's
    ``scratch_url`` (``scratch_url_from_config``, confiture 1.36.0), and fraisier
    passes no ``--scratch-url``, so this key alone decides the tier.

    Raises:
        ValueError: the config is not YAML.
    """
    import yaml

    try:
        raw: Any = yaml.safe_load(confiture_config.read_text()) or {}
    except yaml.YAMLError as exc:
        msg = f"{confiture_config} is not valid YAML: {exc}"
        raise ValueError(msg) from exc
    return isinstance(raw, dict) and bool(raw.get("scratch_url"))


def _check_urls_agree(confiture_config: Path, database_url: str | None) -> None:
    """Refuse when the gate would inspect a different database than was migrated.

    ``migrate validate`` has no ``--database-url``: it connects to whatever its
    ``-c`` config names.  fraisier's deploy, meanwhile, can override the URL from
    fraises.yaml, and that override never reaches the config file.  When the two
    name different databases the honest answer is to refuse — a gate that checks
    the wrong database and reports it clean is worse than no gate at all.  The
    config's URL is compared as confiture connects with it, its ``${VAR}``
    references expanded (:func:`~fraisier.dbops._pgconn.configured_url`).

    Raises:
        ValueError: the two URLs name different databases.
    """
    if not database_url:
        return
    import yaml

    raw: Any = yaml.safe_load(confiture_config.read_text()) or {}
    configured = raw.get("database_url") if isinstance(raw, dict) else None
    if not configured:
        msg = (
            f"post_migrate_check cannot verify it would inspect the database "
            f"this deploy migrated: fraises.yaml sets database.database_url but "
            f"{confiture_config} declares no database_url, and `confiture "
            f"migrate validate` takes no --database-url. Declare it in the "
            f"confiture config, or disable the gate."
        )
        raise ValueError(msg)
    try:
        expanded = configured_url(confiture_config, "database_url")
        if expanded is None:
            msg = "confiture cannot read the file"
            raise ValueError(msg)
        configured_target = _connection_target(expanded)
    except ValueError as exc:
        msg = (
            f"post_migrate_check cannot tell which database {confiture_config} "
            f"names: its database_url is refused ({exc})"
        )
        raise ValueError(msg) from None
    if configured_target != _connection_target(database_url):
        msg = (
            f"post_migrate_check would inspect a different database than this "
            f"deploy migrated: {confiture_config} names "
            f"{configured_target}, the deploy used "
            f"{_connection_target(database_url)}. Refusing rather than "
            f"reporting another database's schema as this one's."
        )
        raise ValueError(msg)


def _reports(stdout: str) -> list[dict[str, Any]]:
    """Every per-check report in *stdout*, whichever shape confiture emitted.

    One requested check produces the bare report; two or more produce an
    envelope keyed by check name.  Anything else raises: an unrecognised payload
    must not be read as "no drift".

    Raises:
        ValueError: the payload is not JSON, or is neither known shape.
    """
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        head = stdout.strip()[:200] or "<empty>"
        msg = f"confiture emitted no JSON report under --format json: {head}"
        raise ValueError(msg) from exc
    if not isinstance(payload, dict):
        msg = f"confiture's JSON report is not an object: {type(payload).__name__}"
        raise ValueError(msg)
    if isinstance(payload.get("checks"), dict):
        return [r for r in payload["checks"].values() if isinstance(r, dict)]
    if "has_critical_drift" in payload:
        return [payload]
    msg = (
        f"confiture's JSON report matches no known shape "
        f"(keys: {sorted(payload)}); refusing to read it as a clean schema"
    )
    raise ValueError(msg)


def _items(reports: Iterable[dict[str, Any]], severity: str) -> tuple[DriftItem, ...]:
    return tuple(
        DriftItem(
            kind=str(item.get("type", "unknown")),
            severity=str(item.get("severity", severity)),
            object_name=str(item.get("object", "?")),
            message=str(item.get("message", "")),
        )
        for report in reports
        for item in report.get("drift_items", [])
        if str(item.get("severity")) == severity
    )


def _escalate(
    warnings: tuple[DriftItem, ...], escalate: Collection[str]
) -> tuple[tuple[DriftItem, ...], tuple[DriftItem, ...]]:
    """Split *warnings* into the ones this deploy will not accept, and the rest.

    confiture grades ``missing_index`` and ``default_mismatch`` ``warning`` and
    leaves ``has_critical_drift`` false, so a database that has lost an index
    its DDL declares is exit 0 and the gate passes (#412).  That grade is
    upstream's and stays upstream's: what an operator names in ``escalate`` is
    not a claim that confiture graded it wrongly, it is a claim about *this*
    deploy.

    Every name reaching here is in :data:`ESCALATABLE_KINDS` —
    :func:`check_schema_drift` refuses the run otherwise — so a kind that
    matches no warning means the drift did not happen, never that the word was
    wrong.

    The escalated item is re-graded rather than carried across at its original
    severity, so the log reads the way the verdict now behaves — a line
    announcing critical drift must not name a ``WARNING`` inside it.
    :attr:`DriftItem.message` is confiture's own words either way; only the
    grade is fraisier's.
    """
    if not escalate:
        return (), warnings
    risen = tuple(item for item in warnings if item.kind in escalate)
    kept = tuple(item for item in warnings if item.kind not in escalate)
    return tuple(replace(item, severity="critical") for item in risen), kept


def _stale_overloads(reports: Iterable[dict[str, Any]]) -> tuple[DriftItem, ...]:
    """The signatures check's findings, which it does not put in ``drift_items``.

    ``--check-live-drift`` reports a list of graded ``drift_items``;
    ``--check-signatures`` reports ``stale_overloads`` and sets
    ``has_critical_drift``.  A reader that knows only the first shape fails the
    deploy with "0 critical schema drift item(s)" and names nothing — while the
    payload it just read held the signature *and* the ``DROP FUNCTION`` that
    resolves it.

    Every stale overload is critical: the check has no lesser grade, and
    ``has_critical_drift`` is a plain alias for ``has_drift`` upstream.
    """
    return tuple(
        _stale_overload_item(overload)
        for report in reports
        for overload in report.get("stale_overloads", [])
        if isinstance(overload, dict)
    )


def _stale_overload_item(overload: dict[str, Any]) -> DriftItem:
    """One stale overload, with the signatures that frame it and its remedy.

    The source signatures are named because a bare "live has one the source
    does not" leaves the operator to guess which call site moved; the
    ``DROP FUNCTION`` is carried verbatim from confiture rather than rebuilt
    here, so what the log says to run is what upstream computed.
    """
    declared = [str(sig) for sig in overload.get("source_signatures") or []]
    return DriftItem(
        kind="stale_overload",
        severity="critical",
        object_name=str(overload.get("stale_signature", "?")),
        message=(
            f"live has an overload the source no longer declares "
            f"(source declares: {', '.join(declared) or 'none'}); "
            f"remediation: {overload.get('drop_sql', '?')}"
        ),
    )


#: The code fraisier puts on its own note when confiture's build envelope
#: cannot be read.  Not a confiture code — nothing upstream owns this.
_ENVELOPE_UNREADABLE = "FRAISIER_BUILD_ENVELOPE"


def _duplicate_note(duplicate: dict[str, Any]) -> BuildNote:
    """An object the build defines more than once, rendered from its own tokens.

    ``wins`` is carried verbatim rather than expanded into confiture's prose
    for it: a restatement of upstream semantics inside fraisier is a thing that
    goes stale without anything failing.
    """
    definitions = duplicate.get("definitions") or []
    places = ", ".join(
        str(d.get("file", "?")) for d in definitions if isinstance(d, dict)
    )
    identity = str(duplicate.get("identity", "?"))
    kind = str(duplicate.get("kind", "object"))
    return BuildNote(
        code=str(duplicate.get("rule_id", "build_000")),
        severity="warning",
        message=(
            f"{kind} {identity} is defined {len(definitions)} times in one "
            f"build ({places}); wins: {duplicate.get('wins', '?')}"
        ),
        file=next(
            (
                str(d["file"])
                for d in definitions
                if isinstance(d, dict) and d.get("file")
            ),
            None,
        ),
    )


def _build_notes(stdout: str) -> tuple[BuildNote, ...]:
    """Everything the build said about itself, from its ``--format json`` envelope.

    ``warnings[]`` and ``duplicates[]`` are separate keys upstream and one
    channel here: both say the built schema is not what the checkout looks like
    it says, which is exactly the fact a drift verdict needs next to it.

    Neither key is required.  An older confiture that omits ``warnings``
    yields nothing rather than raising, which is why #401 needs no floor bump.

    Raises:
        ValueError: *stdout* is not a JSON object — the caller decides whether
            that is worth a note or worth nothing, since only it knows whether
            the build succeeded.
    """
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        head = stdout.strip()[:200] or "<empty>"
        msg = f"confiture build emitted no JSON envelope under --format json: {head}"
        raise ValueError(msg) from exc
    if not isinstance(payload, dict):
        msg = (
            f"confiture build's JSON envelope is not an object: {stdout.strip()[:200]}"
        )
        raise ValueError(msg)
    warnings = [
        BuildNote(
            code=str(entry.get("code", "?")),
            severity=str(entry.get("severity", "warning")),
            message=str(entry.get("message", "")),
            file=entry.get("file") and str(entry["file"]),
        )
        for entry in (payload.get("warnings") or [])
        if isinstance(entry, dict)
    ]
    duplicates = [
        _duplicate_note(entry)
        for entry in (payload.get("duplicates") or [])
        if isinstance(entry, dict)
    ]
    return tuple(warnings + duplicates)


def _notes_or_none(stdout: str) -> tuple[BuildNote, ...]:
    """The build's notes when it emitted an envelope; nothing when it did not.

    The failed path needs no "envelope unreadable" note of its own: whatever
    went wrong is already the subject of :func:`_build_error`.
    """
    try:
        return _build_notes(stdout)
    except ValueError:
        return ()


def _build_error(build: subprocess.CompletedProcess[str]) -> str:
    """Why the build failed, preferring the envelope to the raw streams.

    Under ``--format json`` the streams are split the other way round from what
    a reader expects: stdout carries ``{"ok": false, "error": {...}}`` and
    stderr carries only the progress line.  Reading ``(stderr or stdout)`` —
    which is what this did before #401 — hands the operator
    ``🔨 Building schema for environment: production`` and drops the error.

    Falls back to the raw streams for the failures that emit no envelope at
    all: a missing binary, a kill, a wrapper script.

    Reads the envelope through the same helpers as :func:`_no_verdict_reason`,
    which needed the identical treatment on the validate path and did not have
    it — the fix had sat twenty lines from the defect since #401. One way in
    means the next path to need it borrows rather than re-derives.
    """
    message = envelope_error_message(build.stdout)
    if message:
        hint = envelope_error_actionable(build.stdout)
        code = envelope_error_code(build.stdout) or "?"
        return f"{code}: {message}" + (f" ({hint})" if hint else "")
    return (build.stderr or build.stdout).strip()[:400]


def _run(
    cmd: list[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    log.debug("post_migrate_check: %s", " ".join(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)


#: confiture's refusal to compare a schema whose identifiers need quotes (#505).
_REFUSED_TO_COMPARE = "DIFFER_403"


def _coverage_lost(code: str | None) -> str:
    """The sentence a ``DIFFER_403`` needs and its own message does not carry.

    Every other no-verdict cause announces itself as one: a build that failed, a
    database that could not be reached, a payload in no known shape.  This one
    names *a single column* and suggests a rename, which reads like a naming nit
    — and an operator running ``on_critical: warn`` reads a naming nit and
    ships.

    What it actually is: confiture refuses **before** it compares, so nothing
    about the schema was measured.  Measured here rather than reasoned about —
    ``.phases/2026-09-29-confiture-1-26-probe/probe_403_masks.py``, confiture
    1.26.0, one table, three databases:

    ====================  ==========================================
    tree                  what the gate reported
    ====================  ==========================================
    bare names, column
    dropped live          ``CRITICAL missing_column app.tb_item.extra``
    ``"createdAt"``,
    nothing dropped       ``DIFFER_403``
    ``"createdAt"``,
    column dropped live   ``DIFFER_403`` — **byte-identical to the row above**
    ====================  ==========================================

    The dropped column was critical drift on the first tree and invisible on the
    third.  So the refusal is not "this name, plus the real findings"; it is the
    loss of every finding, and a message that does not say so lets a schema that
    has lost a table read as one that has lost a capital letter.
    """
    if code != _REFUSED_TO_COMPARE:
        return ""
    return (
        " — confiture refuses before it compares, so NO drift was measured: "
        "this schema is unchecked, not clean"
    )


#: The marker ``confiture build`` writes before each file it concatenates, in each
#: of its built-in separator styles: ``/* ===`` / `` * File: x`` / `` * === */``,
#: ``-- File: x`` and ``# File: x``, each closed by a rule line and a blank line.
_BUILT_FILE_MARKER = re.compile(r"^\W*File: (?P<path>.+?)\s*$")
_BUILT_RULE = "=" * 42
#: Lines from a file marker to that file's first line: the closing rule, a blank.
_MARKER_TO_FIRST_LINE = 3


def _source_line(built: list[str], line: int) -> str | None:
    """``path:line`` in the tree for *line* of a built schema, if it can be told.

    ``None`` for a line before any file, on a separator, or under a separator
    style this does not recognise — a custom template has no fixed shape.
    """
    for index in range(min(line, len(built)) - 1, -1, -1):
        marker = _BUILT_FILE_MARKER.match(built[index])
        if marker is None:
            continue
        closed = (
            index + 2 < len(built)
            and _BUILT_RULE in built[index + 1]
            and not built[index + 2].strip()
        )
        in_file = line - (index + 1) - (_MARKER_TO_FIRST_LINE - 1)
        return f"{marker['path']}:{in_file}" if closed and in_file >= 1 else None
    return None


def _in_the_tree(message: str, built: Path, text: str) -> str:
    """*message* with each ``<built>:<line>`` restated as where the tree writes it.

    confiture 1.49 locates a ``DIFFER_403`` in the file it was handed, which for
    the gate is the schema it built into a temporary directory: gone by the time
    the message is read, and not a file the operator edits. The build marks each
    file it concatenates, so the line maps back to the file under the tree.
    """
    lines = text.splitlines()

    def located(found: re.Match[str]) -> str:
        line = int(found["line"])
        return _source_line(lines, line) or f"line {line} of the built schema"

    return re.sub(re.escape(str(built)) + r":(?P<line>\d+)", located, message)


def _no_verdict_reason(
    run: subprocess.CompletedProcess[str],
    exc: ValueError,
    *,
    built: tuple[Path, str] | None = None,
) -> str:
    """Why ``migrate validate`` gave no readable report — in confiture's words.

    Under ``--format json`` confiture writes its error envelope to **stdout** and
    leaves stderr empty, so reaching for ``stderr`` here reported nothing at all.
    Measured on a ``DIFFER_403``: 573 bytes of envelope on stdout, 0 on stderr,
    and the operator was told only which keys we had failed to recognise — while
    the name that caused it and the rename that fixes it sat unread. That is
    #414's lesson (``--format json`` moves the error between streams) at the call
    site that fix did not reach, and it matters now that confiture refuses a
    schema whose names need quotes on this path too, not only in ``migrate diff``.

    ``stderr`` stays the fallback for a run that wrote no envelope — one that died
    before it could, where what it managed to say is all there is.
    """
    code = envelope_error_code(run.stdout)
    message = envelope_error_message(run.stdout)
    if code or message:
        said = " ".join(part for part in (code, message) if part)
        remedy = envelope_error_actionable(run.stdout)
        tail = f" {remedy}" if remedy else ""
        lost = _coverage_lost(code)
        if built is not None:
            said = _in_the_tree(said, *built)
        return f"confiture migrate validate exit {run.returncode}: {said}{tail}{lost}"
    stderr = run.stderr.strip()[:200]
    detail = f"; {stderr}" if stderr else ""
    return f"{exc} (confiture migrate validate exit {run.returncode}{detail})"


def build_expected_schema(
    *, project_dir: Path, env_name: str, output: Path
) -> subprocess.CompletedProcess[str]:
    """Build the schema the gate grades a live database against, into *output*.

    One spelling of this argv, because two callers need the *same* schema to be
    talking about the same thing: the gate compares it, and
    ``doctor``'s ``post_migrate_check_names_conform`` reads it to predict
    whether confiture will refuse to compare it at all.  A second, drifting copy
    would let the doctor bless a build the gate never runs.

    Returns the completed process rather than the schema text: the caller needs
    the exit code, and the ``--format json`` envelope on **stdout** carries the
    build's notes (see :func:`_build_notes`).
    """
    return _run(
        [
            confiture_executable(),
            "build",
            "--project-dir",
            str(project_dir),
            "--env",
            env_name,
            "--schema-only",
            # Reports duplicate definitions and builds anyway. Without it
            # nothing reaches the envelope's `warnings[]` on a schema-only
            # build, so the channel below would read a key confiture never
            # fills. Measured cost on a 1001-file DDL tree: +0.25s.
            "--warn-duplicates",
            "--output",
            str(output),
            # The schema still goes to --output; this is the envelope, on
            # stdout, with the progress lines moved to stderr.
            "--format",
            "json",
        ]
    )


def check_schema_drift(
    *,
    project_dir: Path,
    confiture_config: Path,
    checks: Sequence[str],
    database_url: str | None = None,
    escalate: Collection[str] = (),
    extra_objects: str = "declared",
) -> DriftResult:
    """Compare the live database against the schema *project_dir* builds.

    Args:
        project_dir: The checkout, the same directory the migration ran in.
        confiture_config: The environment config the migration was driven from.
            Relative paths resolve against *project_dir*.
        checks: Names from :data:`CHECK_FLAGS`.
        database_url: The URL the migration used, when the deploy overrode it.
            Used only to refuse a check aimed at a different database.
        escalate: Names from :data:`ESCALATABLE_KINDS` that must fail this gate
            rather than warn.  Empty — the default — leaves every verdict
            exactly as confiture graded it.  A name outside that list refuses
            the run: it would promote nothing, and a gate that silently
            declines to fire is what this one exists to prevent.
        extra_objects: ``declared`` (the default) leaves confiture's own
            reading of stray objects alone; ``all`` passes ``--extra-objects
            all`` to the live-drift check so every stray object is a warning
            (a stray policy is critical either way from confiture 1.50.0).
            ``escalate`` may name ``extra_object`` only with ``all``.

    Returns:
        A :class:`DriftResult`.  It never raises for an operational failure —
        the caller's ``on_critical`` policy decides what a failed gate costs.
    """
    selected = tuple(checks)
    unknown = [name for name in selected if name not in CHECK_FLAGS]
    if unknown or not selected:
        return DriftResult(
            passed=False,
            checks=selected,
            error=(
                f"no runnable checks: {sorted(unknown)} not in {sorted(CHECK_FLAGS)}"
                if unknown
                else "no checks configured"
            ),
        )

    # The same closed vocabulary as `checks`, enforced in the same place. The
    # config layer validates `escalate` too, but a kind it rejects reaches here
    # unexamined from any other caller, and `_escalate` filters by membership —
    # so a misspelt kind matched no warning, promoted nothing, and the gate
    # passed while the operator believed it would stop. That is the #262 shape
    # the closed list exists to avoid, and it was open on this side of it.
    stray = sorted(set(escalate) - set(ESCALATABLE_KINDS))
    if stray:
        return DriftResult(
            passed=False,
            checks=selected,
            error=(
                f"cannot escalate {stray}: not a drift kind confiture grades "
                f"warning ({', '.join(ESCALATABLE_KINDS)}). Refusing rather "
                f"than running a gate that would never fire on it"
            ),
        )

    # At the default an `extra_object` is graded `info`, which escalation never
    # reads, so naming it there is the same silent no-op as a misspelt kind.  (A
    # stray policy is critical at either setting from confiture 1.50.0, so it
    # needs no escalation.)
    if extra_objects not in EXTRA_OBJECTS_MODES:
        return DriftResult(
            passed=False,
            checks=selected,
            error=(
                f"extra_objects {extra_objects!r} is not one of "
                f"{', '.join(EXTRA_OBJECTS_MODES)}"
            ),
        )
    if "extra_object" in escalate and extra_objects != "all":
        return DriftResult(
            passed=False,
            checks=selected,
            error=(
                "cannot escalate 'extra_object' without extra_objects: all. "
                "confiture grades a stray object `info` unless asked to report "
                "every one, and escalation promotes only warnings, so the gate "
                "would never fire on it (a stray policy needs no escalation: "
                "confiture grades it critical at either setting)"
            ),
        )

    config = confiture_config
    if not config.is_absolute():
        config = (project_dir / config).resolve()

    try:
        env_name = _env_for_build(project_dir, config)
        _check_urls_agree(config, database_url)
        child_env = config_child_env(config, CONFIG_URL_KEYS)
        if _VIEW_REDEFINED in escalate and not _declares_scratch_url(config):
            return DriftResult(
                passed=False,
                checks=selected,
                error=(
                    f"cannot escalate {_VIEW_REDEFINED!r}: {config} sets no "
                    f"scratch_url. confiture compares a view's query only on a "
                    f"scratch server, so without one it never reports this kind "
                    f"and the gate would never fire on it"
                ),
            )
    except (ValueError, OSError) as exc:
        return DriftResult(passed=False, checks=selected, error=str(exc))

    with tempfile.TemporaryDirectory(prefix="fraisier-drift-") as tmp:
        expected = Path(tmp) / "expected_schema.sql"
        build = build_expected_schema(
            project_dir=project_dir, env_name=env_name, output=expected
        )
        if build.returncode != 0:
            return DriftResult(
                passed=False,
                exit_code=build.returncode,
                checks=selected,
                build_notes=_notes_or_none(build.stdout),
                error=(
                    f"could not build the expected schema for env {env_name!r} "
                    f"(confiture build exit {build.returncode}): "
                    f"{_build_error(build)}"
                ),
            )
        # Whatever the build said about the schema the verdict is about to be
        # measured against (#401). An unreadable envelope becomes a note rather
        # than a failed gate: the exit code already vouched for the schema's
        # completeness, so the verdict stands and only the commentary is
        # missing — but it is never dropped in silence, which is the whole bug.
        try:
            notes = _build_notes(build.stdout)
        except ValueError as exc:
            notes = (
                BuildNote(
                    code=_ENVELOPE_UNREADABLE, severity="warning", message=str(exc)
                ),
            )
        if not expected.exists():
            # `migrate validate` reports a missing --schema file as exit 1, the
            # same code as critical drift. Catch it here, where the cause is
            # still legible, rather than reporting a clean database as drifted.
            return DriftResult(
                passed=False,
                checks=selected,
                build_notes=notes,
                error=(f"confiture build exited 0 but wrote no schema to {expected}"),
            )

        # Only --check-signatures reads --schemas; sending it otherwise would
        # claim a scope the requested checks do not have.
        scoped: list[str] = []
        if "signatures" in selected:
            try:
                scoped = ["--schemas", ",".join(_routine_schemas(expected))]
            except OSError as exc:
                return DriftResult(
                    passed=False,
                    checks=selected,
                    build_notes=notes,
                    error=(
                        f"could not read the built schema at {expected} to find "
                        f"the schemas to check signatures in: {exc}"
                    ),
                )

        # `--extra-objects` belongs to `--check-live-drift`; sending it with only
        # the signatures check would claim a scope that check does not have.
        extra = (
            ["--extra-objects", "all"]
            if extra_objects == "all" and "live-drift" in selected
            else []
        )
        validate = _run(
            [
                confiture_executable(),
                "migrate",
                "validate",
                *(CHECK_FLAGS[name] for name in selected),
                *extra,
                *scoped,
                "-c",
                str(config),
                "--schema",
                str(expected),
                "--format",
                "json",
            ],
            env=child_env,
        )

        try:
            reports = _reports(validate.stdout)
        except ValueError as exc:
            # Read while the build is still there: the refusal can locate a
            # name in it, and the operator needs that line in their own tree.
            try:
                built = (expected, expected.read_text(encoding="utf-8"))
            except OSError:
                built = None
            return DriftResult(
                passed=False,
                exit_code=validate.returncode,
                checks=selected,
                build_notes=notes,
                error=_no_verdict_reason(validate, exc, built=built),
            )

    risen, warnings = _escalate(_items(reports, "warning"), escalate)
    critical = _items(reports, "critical") + _stale_overloads(reports) + risen
    drifted = any(report.get("has_critical_drift") for report in reports) or bool(risen)
    return DriftResult(
        passed=not drifted,
        exit_code=validate.returncode,
        critical=critical,
        warnings=warnings,
        checks=selected,
        build_notes=notes,
    )
