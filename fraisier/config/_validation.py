"""Configuration validation for fraises.yaml.

Free functions that validate sections of the raw config dict loaded by
:class:`fraisier.config.loader.FraisierConfig`. They raise
:class:`fraisier.errors.ValidationError` or
:class:`fraisier.errors.ConfigurationError` on invalid input.
"""

import re
from pathlib import PurePosixPath
from typing import Any, cast

from fraisier.config._lazy_env import LazyEnv, is_string_like
from fraisier.config.restore_source import (
    CLUSTER_RE,
    LATEST,
    MIN_TIMEOUT_SECONDS,
    NAME_RE,
    PGBACKREST_KEYS,
    RESTORE_SOURCES,
    TARGET_INSTANT_RE,
)
from fraisier.config.schema import (
    _UNIT_NAME_RE,
    _VALID_STRATEGIES,
    TIMER_FAMILIES,
    RetainEntry,
)
from fraisier.dbops._strategies import ADMIN_STRATEGIES, TEMPLATE_MODES
from fraisier.dbops.operations import TEMPLATE_STRATEGIES
from fraisier.errors import ConfigurationError, ValidationError

_GIT_URL_RE = re.compile(
    r"^("
    r"https?://[^\s]+"
    r"|git@[\w.\-]+:[\w./-]+"
    r"|ssh://[^\s]+"
    r"|/[\w./-]+"
    r")$"
)

_VALID_NOTIFIER_TYPES = frozenset(
    {
        "slack",
        "discord",
        "teams",
        "email",
        "webhook",
        "github_issue",
        "gitlab_issue",
        "gitea_issue",
        "bitbucket_issue",
    }
)

_REQUIRED_FIELDS: dict[str, list[str]] = {
    "slack": ["webhook_url"],
    "discord": ["webhook_url"],
    "teams": ["webhook_url"],
    "email": ["from_email", "to_emails"],
    "webhook": ["url"],
    "github_issue": ["repo"],
    "gitlab_issue": ["repo"],
    "gitea_issue": ["repo"],
    "bitbucket_issue": ["repo"],
}

_VALID_HOOK_TYPES = frozenset({"backup", "audit"})

_REQUIRED_HOOK_FIELDS: dict[str, list[str]] = {
    "backup": ["backup_dir", "database_url"],
    "audit": ["database_path", "signing_key"],
}

_VALID_HOOK_PHASES = frozenset(
    {
        "before_deploy",
        "after_deploy",
        "before_rollback",
        "after_rollback",
        "on_failure",
    }
)


def validate_fraises(fraises: dict) -> None:
    """Validate all fraise configs at load time."""
    if not fraises:
        return
    for name, fraise in fraises.items():
        validate_one_fraise(name, fraise)


def validate_one_fraise(name: str, fraise: Any) -> None:
    """Validate a single fraise (all of its environments).

    Used both by :func:`validate_fraises` (bulk path, e.g. ``fraisier
    validate``'s full traversal) and by the lazy per-section validator
    behind :meth:`FraisierConfig.get_fraise_environment`.
    """
    if not isinstance(fraise, dict):
        return
    for env_config in fraise.get("environments", {}).values():
        if not isinstance(env_config, dict):
            continue
        _validate_environment(name, env_config)


def validate_one_fraise_environment(name: str, env_name: str, env_config: Any) -> None:
    """Validate a single fraise environment.

    Single point of entry for Stage-2 per-env validation behind
    ``FraisierConfig._get_validated_env``. ``env_name`` is unused by the
    underlying validator today but accepted so the call signature carries
    the natural ``(fraise, environment)`` key.
    """
    del env_name  # currently unused — kept for call-site readability
    if not isinstance(env_config, dict):
        return
    _validate_environment(name, env_config)


def validate_servers(servers: dict) -> None:
    """Validate servers section: no machine hostname should appear twice."""
    if not servers:
        return

    machines_to_servers: dict[str, str] = {}
    for logical_server, server_config in servers.items():
        if not isinstance(server_config, dict):
            continue
        machine_list = server_config.get("machine_hostnames", []) or []
        for machine in machine_list:
            if machine in machines_to_servers:
                existing = machines_to_servers[machine]
                raise ValidationError(
                    f"Machine '{machine}' appears under both "
                    f"'{existing}' and '{logical_server}' in servers:. "
                    f"Each machine can only belong to one logical server."
                )
            machines_to_servers[machine] = logical_server


def _is_root_identity(value: object) -> bool:
    text = str(value).strip()
    return text == "root" or (text.isdigit() and int(text) == 0)


def _refuse_root_service_identity(fraise_name: str, env: dict) -> list[str]:
    """``service.user``/``service.group`` become the app unit's ``User=``/``Group=``.

    Root there is a root app unit, running whatever ``service.exec`` names
    (#433, path 9). Defence in depth: the root scaffold-install helper refuses
    such a unit whatever this says, because this runs from deploy-owned code.
    """
    service = env.get("service")
    if not isinstance(service, dict):
        return []
    return [
        f"{fraise_name}: service.{key} may not be root or 0: the app unit would "
        f"run as root (#433)"
        for key in ("user", "group")
        if key in service and _is_root_identity(service[key])
    ]


def _validate_environment(fraise_name: str, env: dict) -> None:
    """Validate a single fraise environment config."""
    errors: list[str] = _refuse_root_service_identity(fraise_name, env)

    # app_path is required when health_check is configured (needs a deploy target)
    if env.get("health_check") and not env.get("app_path"):
        errors.append(f"{fraise_name}: 'app_path' is required")

    # Numeric fields in health_check
    hc = env.get("health_check", {})
    if isinstance(hc, dict):
        for field in ("timeout", "retries"):
            val = hc.get(field)
            if val is not None and not isinstance(val, int | float):
                errors.append(
                    f"{fraise_name}: health_check.{field} must be a number, "
                    f"got {type(val).__name__}"
                )

        # Headers should be a dict
        headers = hc.get("headers")
        if headers is not None and not isinstance(headers, dict):
            errors.append(
                f"{fraise_name}: health_check.headers must be a dict, "
                f"got {type(headers).__name__}"
            )

        # Field mappings should be strings
        for field in ("version_field", "migration_field"):
            val = hc.get(field)
            if val is not None and not isinstance(val, str):
                errors.append(
                    f"{fraise_name}: health_check.{field} must be a string, "
                    f"got {type(val).__name__}"
                )

    # Numeric fields at top level
    for field in ("timeout", "lock_timeout"):
        val = env.get(field)
        if val is not None and not isinstance(val, int | float):
            errors.append(
                f"{fraise_name}: '{field}' must be a number, got {type(val).__name__}"
            )

    # systemd_service name validation — defers content check on LazyEnv;
    # consumers re-check after to_str() at unit-file emission time.
    systemd_service = env.get("systemd_service")
    if systemd_service is not None and not isinstance(systemd_service, LazyEnv):
        base = str(systemd_service)
        base = base.removesuffix(".service")
        if not base or not _UNIT_NAME_RE.match(base):
            errors.append(
                f"{fraise_name}: systemd_service contains invalid characters: "
                f"{systemd_service!r}"
            )

    # systemd_deploy_socket name validation — same LazyEnv deferral.
    systemd_deploy_socket = env.get("systemd_deploy_socket")
    if systemd_deploy_socket is not None and not isinstance(
        systemd_deploy_socket, LazyEnv
    ):
        base = str(systemd_deploy_socket)
        base = base.removesuffix(".socket")
        if not base or not _UNIT_NAME_RE.match(base):
            errors.append(
                f"{fraise_name}: systemd_deploy_socket contains invalid "
                f"characters: {systemd_deploy_socket!r}"
            )

    # ssh: block validation
    ssh = env.get("ssh")
    if ssh is not None:
        if not isinstance(ssh, dict):
            errors.append(
                f"{fraise_name}: 'ssh' must be a mapping, got {type(ssh).__name__}"
            )
        else:
            if not ssh.get("host"):
                errors.append(f"{fraise_name}: ssh.host is required")
            for str_field in ("host", "user", "key_path"):
                val = ssh.get(str_field)
                if val is not None and not is_string_like(val):
                    errors.append(
                        f"{fraise_name}: ssh.{str_field} must be a string, "
                        f"got {type(val).__name__}"
                    )
            port = ssh.get("port")
            if port is not None and not isinstance(port, int):
                errors.append(
                    f"{fraise_name}: ssh.port must be an integer, "
                    f"got {type(port).__name__}"
                )
            strict = ssh.get("strict_host_key")
            if strict is not None and not isinstance(strict, bool):
                errors.append(
                    f"{fraise_name}: ssh.strict_host_key must be a boolean, "
                    f"got {type(strict).__name__}"
                )
            connect_timeout = ssh.get("connect_timeout")
            if connect_timeout is not None and not isinstance(connect_timeout, int):
                errors.append(
                    f"{fraise_name}: ssh.connect_timeout must be an integer, "
                    f"got {type(connect_timeout).__name__}"
                )
            address_family = ssh.get("address_family")
            if address_family is not None and address_family not in (
                "inet",
                "inet6",
                "any",
            ):
                errors.append(
                    f"{fraise_name}: ssh.address_family must be 'inet', 'inet6', "
                    f"or 'any', got {address_family!r}"
                )

    # clone_url format validation — deferred for LazyEnv.
    clone_url = env.get("clone_url")
    if (
        clone_url
        and not isinstance(clone_url, LazyEnv)
        and not _GIT_URL_RE.match(str(clone_url))
    ):
        errors.append(
            f"{fraise_name}: clone_url must be a valid git URL "
            f"(SSH, HTTPS, or absolute path), got: {clone_url!r}"
        )

    # Strategy validation
    db = env.get("database", {})
    if isinstance(db, dict):
        strategy = db.get("strategy")
        if strategy and strategy not in _VALID_STRATEGIES:
            valid = ", ".join(sorted(_VALID_STRATEGIES))
            errors.append(
                f"{fraise_name}: unknown strategy '{strategy}'. Valid: {valid}"
            )
        if strategy == "restore_migrate":
            errors.extend(_validate_restore_migrate(fraise_name, db))
        if strategy in ADMIN_STRATEGIES and not db.get("admin_url"):
            errors.append(
                f"{fraise_name}: strategy '{strategy}' requires "
                "database.admin_url. Fix: add admin_url, e.g. "
                "postgresql:///postgres?host=/var/run/postgresql"
            )
        errors.extend(_validate_database_url(fraise_name, db))
        errors.extend(
            _template_strategy_errors(fraise_name, "database.template_strategy", db)
        )

    # Preflight configuration validation
    if isinstance(db, dict) and db.get("preflight"):
        errors.extend(_validate_preflight(fraise_name, db))

    # post_migrate hook validation (#204)
    if isinstance(db, dict) and db.get("post_migrate") is not None:
        errors.extend(_validate_post_migrate(fraise_name, db))

    # post_migrate_check gate validation (#395)
    if isinstance(db, dict) and db.get("post_migrate_check") is not None:
        errors.extend(_validate_post_migrate_check(fraise_name, db))

    # pre_migrate_dump gate validation (#419)
    if isinstance(db, dict) and db.get("pre_migrate_dump") is not None:
        errors.extend(_validate_pre_migrate_dump(fraise_name, db))

    # smoke_tests validation (#204 PR B)
    if env.get("smoke_tests") is not None:
        errors.extend(_validate_smoke_tests(fraise_name, env))

    # ZFS configuration validation
    zfs_config = env.get("zfs")
    if zfs_config is not None:
        errors.extend(_validate_zfs_config(fraise_name, zfs_config))

    if errors:
        raise ValidationError(
            f"Invalid fraise config: {'; '.join(errors)}",
        )


def _validate_pg_url(fraise_name: str, field: str, value: Any) -> list[str]:
    """Return validation errors for a PostgreSQL URL field.

    ``LazyEnv`` values are accepted without inspecting the URL scheme
    — the scheme check is deferred to consumers, which call
    :func:`validate_pg_url_string` on the resolved value at use time.
    """
    if value is None:
        return []
    if isinstance(value, LazyEnv):
        return []
    if not isinstance(value, str):
        return [
            f"{fraise_name}: database.{field} must be a string, "
            f"got {type(value).__name__}"
        ]
    return validate_pg_url_string(fraise_name, field, value)


def validate_pg_url_string(fraise_name: str, field: str, value: str) -> list[str]:
    """Return errors for a resolved PostgreSQL URL string.

    The URL is read the way libpq reads it (:class:`PgConn`), so a scheme that
    is not ``postgresql://`` and a URL that libpq would read differently from
    fraisier (#493) are both reported, at ``fraisier validate`` time.

    Consumer-side helper: call after :func:`fraisier.config.to_str` if the
    YAML field was sourced from ``!envvar`` and the URL scheme needs
    enforcement (database connection time).
    """
    from fraisier.dbops._pgconn import PgConn
    from fraisier.dbops._url import refuse_url_template

    try:
        refuse_url_template(value)
        PgConn.parse(value).check_in_process()
    except ValueError as exc:
        # Not echoed: the URL may carry a password.
        return [f"{fraise_name}: database.{field}: {exc}"]
    return []


def _validate_zfs_config(fraise_name: str, zfs: Any) -> list[str]:
    """Validate ZFS configuration section."""
    errors: list[str] = []

    if not isinstance(zfs, dict):
        errors.append(
            f"{fraise_name}: 'zfs' must be a mapping, got {type(zfs).__name__}"
        )
        return errors

    # Check enabled flag
    enabled = zfs.get("enabled", False)
    if not isinstance(enabled, bool):
        got = type(enabled).__name__
        errors.append(f"{fraise_name}: zfs.enabled must be a boolean, got {got}")

    if enabled:
        # Required fields when enabled. LazyEnv is truthy and string-like,
        # so the "missing/empty" + type checks pass; the content shape
        # check is deferred (no regex on a deferred value).
        for field in ["pool", "data_dataset"]:
            value = zfs.get(field)
            if not value:
                errors.append(
                    f"{fraise_name}: zfs.{field} is required when ZFS is enabled"
                )
            elif not is_string_like(value):
                got = type(value).__name__
                errors.append(f"{fraise_name}: zfs.{field} must be a string, got {got}")

        # Optional string fields — alphanumeric regex check defers for
        # LazyEnv. Consumers re-validate the resolved value.
        for field in ["snapshot_prefix", "clone_prefix"]:
            value = zfs.get(field)
            if value is not None:
                if not is_string_like(value):
                    got = type(value).__name__
                    errors.append(
                        f"{fraise_name}: zfs.{field} must be a string, got {got}"
                    )
                elif isinstance(value, str) and not re.match(
                    r"^[a-zA-Z_][a-zA-Z0-9_]*$", value
                ):
                    errors.append(
                        f"{fraise_name}: zfs.{field} '{value}'"
                        " must contain only alphanumeric characters"
                        " and underscores, and start with a letter"
                        " or underscore"
                    )

        # Optional numeric fields
        for field in ["max_snapshot_age_days", "snapshot_retention"]:
            value = zfs.get(field)
            if value is not None:
                if not isinstance(value, int):
                    got = type(value).__name__
                    errors.append(
                        f"{fraise_name}: zfs.{field} must be an integer, got {got}"
                    )
                elif value <= 0:
                    errors.append(f"{fraise_name}: zfs.{field} must be positive")

    return errors


def _validate_database_url(fraise_name: str, db: dict) -> list[str]:
    """Return validation errors for database_url and admin_url."""
    errors = _validate_pg_url(fraise_name, "database_url", db.get("database_url"))
    errors.extend(_validate_pg_url(fraise_name, "admin_url", db.get("admin_url")))
    return errors


def _validate_restore_migrate(fraise_name: str, db: dict) -> list[str]:
    """Return validation errors for a restore_migrate database config."""
    errors: list[str] = []
    restore = db.get("restore", {})
    source = restore.get("source", "dump") if isinstance(restore, dict) else "dump"
    if source not in RESTORE_SOURCES:
        errors.append(
            f"{fraise_name}: restore.source must be one of "
            f"{', '.join(RESTORE_SOURCES)}, got {source!r}"
        )
    elif source == "pgbackrest":
        errors.extend(_validate_pgbackrest_source(fraise_name, restore))
    elif not isinstance(restore, dict) or not restore.get("backup_dir"):
        errors.append(
            f"{fraise_name}: strategy 'restore_migrate' requires "
            "database.restore.backup_dir"
        )
    elif "pgbackrest" in restore:
        errors.append(
            f"{fraise_name}: restore.pgbackrest is set but restore.source is "
            f"{source!r}, so the dump would run and pgBackRest would not. Set "
            "restore.source: pgbackrest, or remove the block"
        )
    if not db.get("name"):
        errors.append(
            f"{fraise_name}: strategy 'restore_migrate' requires database.name"
        )
    admin_url = db.get("admin_url")
    if isinstance(admin_url, str) and not validate_pg_url_string(
        fraise_name, "admin_url", admin_url
    ):
        from fraisier.dbops.restore import refuse_multi_host

        try:
            refuse_multi_host(admin_url)
        except ValueError as exc:
            errors.append(f"{fraise_name}: database.admin_url: {exc}")
    if isinstance(restore, dict):
        jobs = restore.get("jobs")
        if jobs is not None:
            if not isinstance(jobs, int) or isinstance(jobs, bool) or jobs < 1:
                errors.append(
                    f"{fraise_name}: restore.jobs must be a positive integer, "
                    f"got {jobs!r}"
                )
        errors.extend(
            _template_strategy_errors(fraise_name, "restore.template_strategy", restore)
        )
        errors.extend(_restore_template_errors(fraise_name, restore))
        pref = restore.get("preferred_compression")
        if pref is not None and not isinstance(pref, LazyEnv):
            valid_algos = {"zstd", "lz4", "gzip", "none"}
            if not isinstance(pref, str) or pref not in valid_algos:
                errors.append(
                    f"{fraise_name}: restore.preferred_compression must be one "
                    f"of {', '.join(sorted(valid_algos))}, got {pref!r}"
                )
    return errors


def _template_strategy_errors(fraise_name: str, key: str, block: dict) -> list[str]:
    """How a template copy is made (#479); absent means ``file_copy``."""
    value = block.get("template_strategy")
    if value is None or value in TEMPLATE_STRATEGIES:
        return []
    return [
        f"{fraise_name}: {key} must be one of {', '.join(TEMPLATE_STRATEGIES)}, "
        f"got {value!r}"
    ]


def _restore_template_errors(fraise_name: str, restore: dict) -> list[str]:
    """``restore.template`` (#481), and refusing a ``create_template`` it contradicts.

    ``create_template: false`` has always meant no template, and ``true`` a
    template; a ``template`` that says otherwise is refused rather than resolved,
    so neither key silently loses.
    """
    value = restore.get("template")
    if value is None:
        return []
    if value not in TEMPLATE_MODES:
        return [
            f"{fraise_name}: restore.template must be one of "
            f"{', '.join(TEMPLATE_MODES)}, got {value!r}"
        ]
    create = restore.get("create_template")
    if create is False and value != "never":
        return [
            f"{fraise_name}: restore.template is {value!r} but "
            "restore.create_template: false forbids a template. Remove "
            "create_template, or set template: never"
        ]
    if create is True and value == "never":
        return [
            f"{fraise_name}: restore.template is 'never' but "
            "restore.create_template: true asks for one. Remove create_template, "
            "or set template: auto or always"
        ]
    return []


def _validate_pgbackrest_source(fraise_name: str, restore: dict) -> list[str]:
    """Validate ``restore.pgbackrest`` (#424).

    Strict, because it is a physical restore: every database in the cluster is
    replaced.  Every string here reaches a root helper's unit file, hence
    :func:`_retain_str`'s refusal of ``!envvar`` and of anything unit-unsafe.
    """
    errors: list[str] = []
    path = f"{fraise_name}: restore.pgbackrest"
    block = restore.get("pgbackrest")
    if not isinstance(block, dict):
        return [
            f"{fraise_name}: restore.source 'pgbackrest' requires a "
            f"restore.pgbackrest mapping (stanza, repo, cluster)"
        ]

    unknown = sorted(set(block) - PGBACKREST_KEYS)
    if unknown:
        errors.append(
            f"{path}: unknown key(s) {unknown}; valid: "
            f"{', '.join(sorted(PGBACKREST_KEYS))}"
        )

    for key, pattern, shape in (
        ("stanza", NAME_RE, "a plain name (letters, digits, '_', '-', '.')"),
        ("cluster", CLUSTER_RE, "<major>/<name>, e.g. 18/staging"),
    ):
        if key not in block:
            errors.append(f"{path}.{key} is required")
            continue
        scratch: list[str] = []
        value = _retain_str(block, key, path, scratch)
        errors.extend(scratch)
        if value is not None and not pattern.fullmatch(value):
            errors.append(f"{path}.{key} {value!r} must be {shape}")

    if "repo" not in block:
        errors.append(f"{path}.repo is required")
    else:
        repo = block["repo"]
        if isinstance(repo, bool) or not isinstance(repo, int) or not 1 <= repo <= 256:
            errors.append(f"{path}.repo must be an integer from 1 to 256, got {repo!r}")

    if "target" in block:
        scratch = []
        target = _retain_str(block, "target", path, scratch)
        errors.extend(scratch)
        if (
            target is not None
            and target != LATEST
            and not TARGET_INSTANT_RE.fullmatch(target)
        ):
            errors.append(
                f"{path}.target {target!r} must be 'latest' or an instant with "
                f"an offset, e.g. '2026-10-01 14:18:37+00' — without one it is "
                f"read in the server's own time zone"
            )

    if "timeout_seconds" in block:
        timeout = block["timeout_seconds"]
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, int)
            or timeout < MIN_TIMEOUT_SECONDS
        ):
            errors.append(
                f"{path}.timeout_seconds must be an integer of at least "
                f"{MIN_TIMEOUT_SECONDS}, got {timeout!r}"
            )
    return errors


def _validate_preflight(fraise_name: str, db: dict) -> list[str]:
    """Return validation errors for a database.preflight config block."""
    errors: list[str] = []
    preflight = db.get("preflight", {})
    if not isinstance(preflight, dict):
        return errors

    enabled = preflight.get("enabled", True)
    strategy = db.get("strategy")

    if enabled and strategy != "restore_migrate":
        errors.append(
            f"{fraise_name}: database.preflight.enabled requires "
            f"strategy 'restore_migrate' (got {strategy!r}). "
            "Preflight only applies to the restore_migrate strategy."
        )

    timeout = preflight.get("timeout_seconds")
    if timeout is not None and timeout <= 0:
        errors.append(
            f"{fraise_name}: database.preflight.timeout_seconds must be "
            f"a positive integer, got {timeout!r}"
        )

    return errors


_VALID_POST_MIGRATE_ON_ERROR = frozenset({"halt", "warn"})


def _validate_smoke_tests(fraise_name: str, env: dict) -> list[str]:
    """Run the smoke_tests loader at config-load time to surface errors.

    Defers to ``fraisier.smoke_tests.load_smoke_tests`` so the schema
    (method, on_failure, JSONPath syntax) is enforced in one place. The
    base_url is derived from the env's ``health_check.url`` if any.
    """
    from urllib.parse import urlparse

    from fraisier.errors import ConfigurationError
    from fraisier.smoke_tests import load_smoke_tests

    hc = env.get("health_check") or {}
    hc_url = hc.get("url") if isinstance(hc, dict) else None
    base_url: str | None = None
    if hc_url:
        parsed = urlparse(str(hc_url))
        if parsed.scheme and parsed.netloc:
            base_url = f"{parsed.scheme}://{parsed.netloc}"
    try:
        load_smoke_tests(env, base_url=base_url)
    except (ValueError, ConfigurationError) as exc:
        return [f"{fraise_name}: smoke_tests {exc}"]
    return []


def _validate_post_migrate(fraise_name: str, db: dict) -> list[str]:
    """Return validation errors for a database.post_migrate config block."""
    errors: list[str] = []
    entries: Any = db.get("post_migrate")
    if not isinstance(entries, list):
        errors.append(
            f"{fraise_name}: database.post_migrate must be a list, "
            f"got {type(entries).__name__}"
        )
        return errors

    for index, raw_entry in enumerate(entries):
        location = f"database.post_migrate[{index}]"
        if not isinstance(raw_entry, dict):
            errors.append(
                f"{fraise_name}: {location} must be a mapping, "
                f"got {type(raw_entry).__name__}"
            )
            continue

        entry = cast("dict[str, Any]", raw_entry)
        sql_dir = entry.get("sql_dir")
        sql_file = entry.get("sql_file")
        if sql_dir and sql_file:
            errors.append(
                f"{fraise_name}: {location} must specify either sql_dir "
                "or sql_file, not both"
            )
        elif not sql_dir and not sql_file:
            errors.append(f"{fraise_name}: {location} must specify sql_dir or sql_file")

        on_error = entry.get("on_error", "halt")
        if on_error not in _VALID_POST_MIGRATE_ON_ERROR:
            errors.append(
                f"{fraise_name}: {location}.on_error must be 'halt' or "
                f"'warn', got {on_error!r}"
            )

    return errors


#: ``tview_data``: keep TVIEW rows in a dump (the default) or leave them out (#471).
TVIEW_DATA_VALUES = ("keep", "exclude")


def _tview_data_error(block: dict[str, Any], where: str) -> str | None:
    value = block.get("tview_data", "keep")
    if value in TVIEW_DATA_VALUES:
        return None
    return (
        f"{where}.tview_data must be one of {', '.join(TVIEW_DATA_VALUES)}, "
        f"got {value!r}"
    )


def backup_tview_data(backup: Any) -> str:
    """The top-level ``backup.tview_data``, validated; ``keep`` when unset (#471).

    A typo raises rather than meaning ``keep``: whoever asked for lean dumps
    would otherwise get full ones and never be told.
    """
    if not isinstance(backup, dict):
        return "keep"
    error = _tview_data_error(cast("dict[str, Any]", backup), "backup")
    if error:
        raise ValidationError(error)
    return str(backup.get("tview_data", "keep"))


def _validate_pre_migrate_dump(fraise_name: str, db: dict) -> list[str]:
    """Return validation errors for a ``database.pre_migrate_dump`` block (#419).

    Validated whether or not the gate is ``enabled``, for the reason
    :func:`_validate_post_migrate_check` is: a typo found only when someone
    switches the gate on is found too late.

    Only ``keep_last`` is checked. The other keys were read with ``.get()``
    and defaulted long before this function existed, and widening the block's
    validation is not this issue's job; ``keep_last`` earns it because a wrong
    value is worse than an absent one — ``0`` would delete the rollback point
    for the migration about to run.
    """
    errors: list[str] = []
    raw_block: Any = db.get("pre_migrate_dump")
    location = "database.pre_migrate_dump"
    if not isinstance(raw_block, dict):
        errors.append(
            f"{fraise_name}: {location} must be a mapping, "
            f"got {type(raw_block).__name__}"
        )
        return errors

    block = cast("dict[str, Any]", raw_block)

    # `bool` is an `int` in Python, so `true` would otherwise read as 1 — and a
    # plausible typo silently becoming a one-hour window, or a one-dump corpus.
    if "keep_last" in block:
        keep_last = block["keep_last"]
        if isinstance(keep_last, bool) or not isinstance(keep_last, int):
            errors.append(
                f"{fraise_name}: {location}.keep_last must be an integer, "
                f"got {type(keep_last).__name__}"
            )
        elif keep_last < 1:
            errors.append(
                f"{fraise_name}: {location}.keep_last must be at least 1, got "
                f"{keep_last}; the newest dump is the rollback point for the "
                f"migration about to run"
            )

    # Applied by a timer now (#420), with nobody watching: 0 would expire every
    # dump the moment it is written, and `"72"` would raise at prune time.
    if "retention_hours" in block:
        hours = block["retention_hours"]
        if isinstance(hours, bool) or not isinstance(hours, int):
            errors.append(
                f"{fraise_name}: {location}.retention_hours must be an integer, "
                f"got {type(hours).__name__}"
            )
        elif hours < 1:
            errors.append(
                f"{fraise_name}: {location}.retention_hours must be at least 1, "
                f"got {hours}"
            )

    # Both reach a unit file verbatim now (#420), where `ReadWritePaths=` splits
    # on whitespace — so a space would grant a second path — a newline appends
    # a directive and `%` expands.
    output_dir = block.get("output_dir")
    if output_dir and not isinstance(output_dir, LazyEnv):
        text = str(output_dir)
        where = f"{fraise_name}: {location}.output_dir"
        if _reject_unit_unsafe(text, where, errors) and any(
            char.isspace() for char in text
        ):
            errors.append(
                f"{where} {text!r} contains whitespace, which splits it into "
                f"several paths in ReadWritePaths="
            )

    tview_error = _tview_data_error(block, f"{fraise_name}: {location}")
    if tview_error:
        errors.append(tview_error)

    if "prune_schedule" in block:
        prune_errors: list[str] = []
        schedule = _retain_str(
            block, "prune_schedule", f"{fraise_name}: {location}", prune_errors
        )
        errors.extend(prune_errors)
        if schedule is not None and not (
            schedule.lower() in _SCHEDULE_KEYWORDS or _SCHEDULE_RE.match(schedule)
        ):
            errors.append(
                f"{fraise_name}: {location}.prune_schedule {schedule!r} does not "
                f"look like a systemd OnCalendar expression (e.g. 'daily' or "
                f"'*-*-* 05:30:00 UTC'). Check it on the host with "
                f"`systemd-analyze calendar`"
            )
    return errors


def _validate_post_migrate_check(fraise_name: str, db: dict) -> list[str]:
    """Return validation errors for a ``database.post_migrate_check`` block (#395).

    Validated whether or not the gate is ``enabled``: a typo found only when
    someone switches the gate on is found too late, and a gate that is believed
    to be running while it quietly does nothing is worse than no gate.
    """
    from fraisier.post_migrate_check import (
        ON_CRITICAL,
        ON_EMPTY,
        VALID_CHECKS,
        VALID_ESCALATIONS,
        VALID_EXTRA_OBJECTS,
    )

    errors: list[str] = []
    raw_block: Any = db.get("post_migrate_check")
    location = "database.post_migrate_check"
    if not isinstance(raw_block, dict):
        errors.append(
            f"{fraise_name}: {location} must be a mapping, "
            f"got {type(raw_block).__name__}"
        )
        return errors

    block = cast("dict[str, Any]", raw_block)
    checks = block.get("checks", list(VALID_CHECKS[:1]))
    if not isinstance(checks, list):
        errors.append(
            f"{fraise_name}: {location}.checks must be a list, "
            f"got {type(checks).__name__}"
        )
    elif not checks:
        errors.append(
            f"{fraise_name}: {location}.checks must name at least one check "
            f"({', '.join(VALID_CHECKS)}); an enabled gate that runs nothing "
            f"reports nothing"
        )
    else:
        unknown = [name for name in checks if name not in VALID_CHECKS]
        if unknown:
            errors.append(
                f"{fraise_name}: {location}.checks has unknown check(s) "
                f"{unknown}; valid: {', '.join(VALID_CHECKS)}"
            )

    on_critical = block.get("on_critical", "fail")
    if on_critical not in ON_CRITICAL:
        errors.append(
            f"{fraise_name}: {location}.on_critical must be "
            f"{' or '.join(repr(v) for v in ON_CRITICAL)}, got {on_critical!r}"
        )

    on_empty = block.get("on_empty", "fail")
    if on_empty not in ON_EMPTY:
        errors.append(
            f"{fraise_name}: {location}.on_empty must be "
            f"{' or '.join(repr(v) for v in ON_EMPTY)}, got {on_empty!r}"
        )

    # A misspelt escalation is the worst failure this gate has: the operator has
    # said "stop the deploy that loses a foreign key", nothing says otherwise,
    # and every such deploy ships. So the vocabulary is closed and the error
    # names it — the same reason `checks` is validated rather than filtered.
    escalate = block.get("escalate", [])
    if not isinstance(escalate, list):
        errors.append(
            f"{fraise_name}: {location}.escalate must be a list, "
            f"got {type(escalate).__name__}"
        )
    else:
        unknown = [kind for kind in escalate if kind not in VALID_ESCALATIONS]
        if unknown:
            errors.append(
                f"{fraise_name}: {location}.escalate has unknown drift kind(s) "
                f"{unknown}; valid: {', '.join(VALID_ESCALATIONS)}"
            )

    # `extra_object` is a warning only when confiture is asked to report every
    # stray object; at the default it is `info`, which escalation never reads.
    # Naming it without the opt-in is a gate that cannot fire.
    extra_objects = block.get("extra_objects", "declared")
    if extra_objects not in VALID_EXTRA_OBJECTS:
        errors.append(
            f"{fraise_name}: {location}.extra_objects must be one of "
            f"{', '.join(VALID_EXTRA_OBJECTS)}, got {extra_objects!r}"
        )
    elif (
        isinstance(escalate, list)
        and "extra_object" in escalate
        and extra_objects != "all"
    ):
        errors.append(
            f"{fraise_name}: {location}.escalate names extra_object, which needs "
            f"{location}.extra_objects: all (at the default confiture grades a "
            f"stray object info, and escalation only promotes warnings; a stray "
            f"policy needs neither, confiture grades it critical)"
        )

    return errors


def _endpoint(url: Any) -> tuple[str, int] | None:
    """``(host, port)`` a database URL reaches, or ``None`` if it cannot be known.

    Read as libpq reads it (:class:`PgConn`). A ``!envvar`` is not resolved
    here — this runs at load, before secrets are necessarily present — so it
    cannot prove a collision; nor can a URL ``PgConn`` refuses, which
    validation reports, or one naming several hosts.  Never guesses.

    A ``hostaddr`` is the address libpq connects to, so it is the endpoint;
    the host then only names the server for TLS and authentication.
    """
    if isinstance(url, LazyEnv) or not url:
        return None
    from fraisier.dbops._pgconn import PgConn

    try:
        conn = PgConn.parse(str(url))
    except ValueError:
        return None
    host = conn.params.get("hostaddr") or conn.host
    if not host or "," in host:
        return None
    return host, conn.port or 5432


def validate_restore_clusters(fraises: dict) -> None:
    """Refuse a pgBackRest restore whose cluster another database lives in (#424).

    A physical restore replaces the **whole** cluster: every database in it, and
    its roles and password hashes.  So a cluster has to belong to one restoring
    fraise and environment, and two ways of breaking that are detectable here:

    * two environments naming the same ``cluster`` on the same host, and
    * another database reached through the same ``host:port`` — two clusters by
      name and one by address, which is the case that costs somebody else's data.

    Hosts are told apart by an environment's ``server:``; ``!envvar`` URLs are not
    inspected and so cannot prove a collision.  Cheap and structural, run at load.
    """
    restoring: list[tuple[str, str, Any, str, tuple[str, int] | None]] = []
    others: list[tuple[str, str, Any, tuple[str, int]]] = []
    for fraise_name, fraise in (fraises or {}).items():
        if not isinstance(fraise, dict):
            continue
        for env_name, env in (fraise.get("environments") or {}).items():
            db = env.get("database") if isinstance(env, dict) else None
            if not isinstance(db, dict):
                continue
            server = env.get("server")
            restore = db.get("restore")
            if isinstance(restore, dict) and restore.get("source") == "pgbackrest":
                block = restore.get("pgbackrest")
                cluster = str(block.get("cluster")) if isinstance(block, dict) else ""
                restoring.append(
                    (
                        fraise_name,
                        env_name,
                        server,
                        cluster,
                        _endpoint(db.get("admin_url")),
                    )
                )
                continue
            for key in ("admin_url", "database_url"):
                endpoint = _endpoint(db.get(key))
                if endpoint is not None:
                    others.append((fraise_name, env_name, server, endpoint))
                    break

    errors: list[str] = []
    for i, (fraise, env, server, cluster, endpoint) in enumerate(restoring):
        for (
            other_fraise,
            other_env,
            other_server,
            other_cluster,
            other_endpoint,
        ) in restoring[i + 1 :]:
            if other_server == server and other_cluster == cluster:
                errors.append(
                    f"{fraise}/{env} and {other_fraise}/{other_env} both restore "
                    f"cluster {cluster!r}"
                    f"{f' on {server}' if server else ''}: a physical restore replaces "
                    f"every database in it, so each cluster needs one fraise and "
                    f"environment"
                )
            elif (
                other_server == server
                and endpoint is not None
                and endpoint == other_endpoint
            ):
                errors.append(
                    f"{fraise}/{env} and {other_fraise}/{other_env} both reach "
                    f"{endpoint[0]}:{endpoint[1]}, one cluster: a physical restore "
                    f"would replace the other's database"
                )
        for other_fraise, other_env, other_server, other_endpoint in others:
            if (
                other_server == server
                and endpoint is not None
                and endpoint == other_endpoint
            ):
                errors.append(
                    f"{fraise}/{env} restores cluster {cluster!r}, which "
                    f"{other_fraise}/{other_env} also uses "
                    f"({endpoint[0]}:{endpoint[1]}): a physical restore replaces "
                    f"every database in the cluster, "
                    f"{other_fraise}'s included"
                )
    if errors:
        raise ValidationError("Invalid restore clusters: " + "; ".join(errors))


def validate_branch_mapping(branch_mapping: dict, fraises: dict) -> None:
    """Validate branch_mapping entries at load time."""
    if not branch_mapping:
        return

    for branch, mapping in branch_mapping.items():
        entries = [mapping] if isinstance(mapping, dict) else mapping
        if not isinstance(entries, list):
            continue

        seen: set[tuple[str, str]] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            fraise_name = entry.get("fraise") or entry.get("fraise_name")
            environment = entry.get("environment")

            if not fraise_name:
                raise ConfigurationError(
                    f"branch_mapping[{branch}]: entry missing 'fraise' key",
                )
            if not environment:
                raise ConfigurationError(
                    f"branch_mapping[{branch}]: entry missing 'environment' key",
                )

            if fraise_name not in fraises:
                raise ConfigurationError(
                    f"branch_mapping[{branch}]: fraise '{fraise_name}' "
                    f"not found in fraises config",
                )

            fraise_cfg = fraises[fraise_name]
            envs = fraise_cfg.get("environments", {})
            if environment not in envs:
                raise ConfigurationError(
                    f"branch_mapping[{branch}]: environment '{environment}' "
                    f"not found for fraise '{fraise_name}'",
                )

            pair = (fraise_name, environment)
            if pair in seen:
                raise ConfigurationError(
                    f"branch_mapping[{branch}]: duplicate "
                    f"({fraise_name}, {environment})",
                )
            seen.add(pair)


def validate_service_manager(service_manager: str | None) -> None:
    """Validate service_manager field."""
    if service_manager is None:
        return
    valid_values = {"systemd", "rc"}
    if service_manager not in valid_values:
        raise ValidationError(
            f"Invalid service_manager: {service_manager!r}. "
            f"Must be one of: {', '.join(sorted(valid_values))}"
        )


def validate_notifications(notifications: dict) -> None:
    """Validate the notifications: section."""
    if not notifications:
        return
    errors: list[str] = []
    for event_key in ("on_failure", "on_rollback", "on_success"):
        for notifier_cfg in notifications.get(event_key, []):
            if not isinstance(notifier_cfg, dict):
                continue
            ntype = notifier_cfg.get("type", "")
            if ntype not in _VALID_NOTIFIER_TYPES:
                valid = ", ".join(sorted(_VALID_NOTIFIER_TYPES))
                errors.append(f"Unknown notifier type '{ntype}'. Valid: {valid}")
                continue
            required = _REQUIRED_FIELDS.get(ntype, [])
            errors.extend(
                f"Notifier '{ntype}' missing required field '{req}'"
                for req in required
                if not notifier_cfg.get(req)
            )
    if errors:
        raise ValidationError(f"Invalid notification config: {'; '.join(errors)}")


def validate_hooks(hooks: dict) -> None:
    """Validate the hooks: section."""
    if not hooks:
        return
    errors: list[str] = []
    for phase_key in hooks:
        if phase_key not in _VALID_HOOK_PHASES:
            valid = ", ".join(sorted(_VALID_HOOK_PHASES))
            errors.append(f"Unknown hook phase '{phase_key}'. Valid: {valid}")
            continue
        for hook_cfg in hooks.get(phase_key, []):
            if not isinstance(hook_cfg, dict):
                continue
            htype = hook_cfg.get("type", "")
            if htype not in _VALID_HOOK_TYPES:
                valid = ", ".join(sorted(_VALID_HOOK_TYPES))
                errors.append(f"Unknown hook type '{htype}'. Valid: {valid}")
                continue
            required = _REQUIRED_HOOK_FIELDS.get(htype, [])
            errors.extend(
                f"Hook '{htype}' missing required field '{req}'"
                for req in required
                if not hook_cfg.get(req)
            )
    if errors:
        raise ValidationError(f"Invalid hooks config: {'; '.join(errors)}")


# ---------------------------------------------------------------------------
# backup.environments.<env>.retain (#339)
# ---------------------------------------------------------------------------

# A unit filename component and a `--name` argv element. Deliberately
# narrower than a path: it identifies an entry, it does not locate one.
_RETAIN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

# POSIX-ish username. The leading-letter rule is not cosmetic: it is what
# stops a `user:` of `-rf` from reaching a command line as an option.
_RETAIN_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\$?$")

# Conservative OnCalendar shape. `systemd-analyze calendar` stays the
# on-host authority — shelling out to it here would make every fraisier
# invocation on a laptop depend on systemd being installed — so this only
# has to reject what is obviously not a calendar expression.
_SCHEDULE_KEYWORDS = frozenset(
    {
        "minutely",
        "hourly",
        "daily",
        "weekly",
        "monthly",
        "quarterly",
        "semiannually",
        "yearly",
        "annually",
    }
)
_SCHEDULE_RE = re.compile(
    r"^"
    r"(?:[A-Za-z]{3}(?:[.,][.,]?[A-Za-z]{3})*\s+)?"  # optional weekday(s)
    r"(?:[\d*/,.-]+-[\d*/,.-]+-[\d*/,.-]+\s+)?"  # optional date
    r"[\d*/,.]{1,4}:[\d*/,.]{1,4}(?::[\d*/,.]{1,4})?"  # time
    r"(?:\s+[A-Za-z0-9/_+-]+)?"  # optional timezone
    r"\Z"
)

# systemd expands these inside a unit file, so a validated string would not
# be the string the unit acts on. `$` is here for the same reason one level
# down: ExecStart is not shell, but ReadWritePaths= and the shell scripts
# that read these values are not all one hop away.
_UNIT_UNSAFE_CHARS = ("\n", "\r", "%", "$", "`", ";")


def _reject_unit_unsafe(value: str, path: str, errors: list[str]) -> bool:
    """Record an error if *value* cannot be written into a unit file.

    Returns True when *value* is clean, so callers can skip the
    field-specific checks that would otherwise report the same string twice.
    """
    for char in _UNIT_UNSAFE_CHARS:
        if char in value:
            errors.append(
                f"{path}: {char!r} is not allowed — this value is written "
                f"verbatim into a systemd unit file, where a newline appends "
                f"a directive and '%' expands to something else"
            )
            return False
    return True


def _retain_str(entry: dict, key: str, path: str, errors: list[str]) -> str | None:
    """Read *key* off *entry* as a plain, unit-safe string."""
    value = entry.get(key)
    if isinstance(value, LazyEnv):
        errors.append(
            f"{path}.{key}: !envvar is not supported here — the value is baked "
            f"into a unit file at scaffold time, where the variable is not set"
        )
        return None
    if not isinstance(value, str) or not value:
        errors.append(f"{path}.{key}: expected a non-empty string")
        return None
    if not _reject_unit_unsafe(value, f"{path}.{key}", errors):
        return None
    return value


def _retain_int(
    entry: dict, key: str, path: str, errors: list[str], *, minimum: int
) -> int | None:
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append(f"{path}.{key}: expected an integer, got {value!r}")
        return None
    if value < minimum:
        errors.append(f"{path}.{key}: must be >= {minimum}, got {value}")
        return None
    return value


def _validate_retain_dir(entry: dict, path: str, errors: list[str]) -> str | None:
    from fraisier.dbops._validation import validate_file_path

    value = _retain_str(entry, "dir", path, errors)
    if value is None:
        return None
    if not value.startswith("/"):
        errors.append(
            f"{path}.dir: must be an absolute path — it becomes a "
            f"ReadWritePaths= grant, which systemd resolves against nothing"
        )
        return None
    try:
        validate_file_path(value)
    except ValueError as exc:
        errors.append(f"{path}.dir: {exc}")
        return None
    return value


def _validate_retain_match(entry: dict, path: str, errors: list[str]) -> str:
    if "match" not in entry:
        return "*.dump"
    value = _retain_str(entry, "match", path, errors)
    if value is None:
        return "*.dump"
    if value.startswith("/") or ".." in PurePosixPath(value).parts:
        errors.append(
            f"{path}.match: must stay inside dir: — a glob reaching outside it "
            f"names files ReadWritePaths= never granted, so the prune would "
            f"silently do nothing"
        )
    return value


def _validate_retain_name(
    entry: dict, directory: str | None, path: str, errors: list[str]
) -> str | None:
    if "name" in entry:
        value = _retain_str(entry, "name", path, errors)
        if value is None:
            return None
        if not _RETAIN_NAME_RE.match(value):
            errors.append(
                f"{path}.name: {value!r} is not a safe identifier — it becomes "
                f"a unit filename and a `--name` argument "
                f"(letters, digits, '_' and '-' only)"
            )
            return None
        return value

    if directory is None:
        return None
    derived = PurePosixPath(directory).name
    if not _RETAIN_NAME_RE.match(derived):
        errors.append(
            f"{path}: the name derived from dir: is {derived!r}, which is not a "
            f"safe unit-name component — declare an explicit `name:` for this "
            f"entry (letters, digits, '_' and '-' only)"
        )
        return None
    return derived


def _validate_retain_schedule(entry: dict, path: str, errors: list[str]) -> str | None:
    value = _retain_str(entry, "schedule", path, errors)
    if value is None:
        return None
    if value.lower() in _SCHEDULE_KEYWORDS or _SCHEDULE_RE.match(value):
        return value
    errors.append(
        f"{path}.schedule: {value!r} does not look like a systemd OnCalendar "
        f"expression (e.g. 'daily' or '*-*-* 05:30:00 UTC'). Check it on the "
        f"host with `systemd-analyze calendar`"
    )
    return None


def _validate_retain_user(
    entry: dict, path: str, default_user: str, errors: list[str]
) -> str | None:
    """The account the prune runs as, which becomes a ``User=`` directive.

    ``scaffold.deploy_user`` is checked on the same rule as a declared
    ``user:``. It reaches the same directive, and a value that is trusted
    everywhere else in the config is still not one that should be able to
    reach a unit file unexamined.
    """
    if "user" in entry:
        source = f"{path}.user"
        value = _retain_str(entry, "user", path, errors)
        if value is None:
            return None
    else:
        source = "scaffold.deploy_user"
        value = default_user
        if not _reject_unit_unsafe(value, source, errors):
            return None

    if not _RETAIN_USER_RE.match(value):
        errors.append(
            f"{source}: {value!r} is not a valid username — it becomes a "
            f"User= directive, and a leading '-' would reach a command line "
            f"as an option"
        )
        return None
    if _is_root_identity(value):
        errors.append(
            f"{source}: {value!r} would run the prune as root, from the deploy "
            f"user's copy of fraisier (#433); use the owner of the corpus, "
            f"e.g. postgres"
        )
        return None
    return value


def _parse_one_retain_entry(
    entry: Any,
    *,
    environment: str,
    index: int,
    default_user: str,
    errors: list[str],
) -> RetainEntry | None:
    path = f"backup.environments.{environment}.retain[{index}]"
    if not isinstance(entry, dict):
        errors.append(f"{path}: expected a mapping, got {type(entry).__name__}")
        return None

    directory = _validate_retain_dir(entry, path, errors)
    name = _validate_retain_name(entry, directory, path, errors)
    schedule = _validate_retain_schedule(entry, path, errors)
    match = _validate_retain_match(entry, path, errors)
    retention_days = _retain_int(entry, "retention_days", path, errors, minimum=1)
    keep_minimum = (
        _retain_int(entry, "keep_minimum", path, errors, minimum=0)
        if "keep_minimum" in entry
        else 3
    )

    user = _validate_retain_user(entry, path, default_user, errors)

    # Absent means no threshold (#344), so its absence is not a validation
    # failure and must not join the None-check below — unlike keep_minimum,
    # whose default is a number rather than "unset".
    min_free_gb: int | None = None
    min_free_ok = True
    if "min_free_gb" in entry:
        # minimum=1: keep_minimum: 0 is meaningful (no floor), but
        # min_free_gb: 0 would mean "warn below zero free bytes", which is a
        # policy nobody intends. Omitting the key is how you have no threshold.
        min_free_gb = _retain_int(entry, "min_free_gb", path, errors, minimum=1)
        min_free_ok = min_free_gb is not None

    if (
        None in (directory, name, schedule, retention_days, keep_minimum, user)
        or not min_free_ok
    ):
        return None
    return RetainEntry(
        environment=environment,
        name=cast("str", name),
        dir=cast("str", directory),
        schedule=cast("str", schedule),
        retention_days=cast("int", retention_days),
        match=match,
        keep_minimum=cast("int", keep_minimum),
        user=cast("str", user),
        min_free_gb=min_free_gb,
    )


def _reject_duplicate_names(
    entries: list[tuple[int, RetainEntry]], environment: str, errors: list[str]
) -> None:
    """Two entries in one environment cannot share a name.

    Not auto-disambiguated with a hash: the two would then render units
    whose names change whenever the config around them does, and an
    operator who ran `systemctl status` on one would be reading the other.
    """
    by_name: dict[str, list[int]] = {}
    for index, entry in entries:
        by_name.setdefault(entry.name, []).append(index)
    for name, indices in sorted(by_name.items()):
        if len(indices) > 1:
            listed = " and ".join(
                f"backup.environments.{environment}.retain[{i}]" for i in indices
            )
            errors.append(
                f"{listed} both resolve to the entry name {name!r}. Two entries "
                f"in one environment cannot share a name — they would render "
                f"the same unit. Declare an explicit `name:` on one of them"
            )


def parse_retain_entries(
    backup: Any,
    *,
    known_environments: set[str],
    default_user: str,
) -> tuple[RetainEntry, ...]:
    """Parse and validate ``backup.environments.<env>.retain`` (#339).

    Args:
        backup: The raw top-level ``backup:`` mapping, which every other
            consumer reads unvalidated. Only the ``environments:`` key is
            claimed here, so a pre-#339 ``backup:`` block parses to nothing.
        known_environments: Every environment name some fraise or the global
            ``environments:`` section declares. A ``retain`` block naming
            anything else renders units ``_env_active`` never activates —
            copied, gated, and never firing, which is the incident's own
            failure mode.
        default_user: ``scaffold.deploy_user``, the owner of a corpus that
            arrived over fraisier's own rsync push.

    Returns:
        Every entry across every environment, in declaration order.

    Raises:
        ValidationError: Any entry is invalid. All problems in the section
            are collected first, so one run names them all.
    """
    if not isinstance(backup, dict):
        return ()
    environments = backup.get("environments")
    if not environments:
        return ()

    errors: list[str] = []
    if not isinstance(environments, dict):
        raise ValidationError(
            f"backup.environments: expected a mapping of environment name to "
            f"retention policy, got {type(environments).__name__}"
        )

    parsed: list[RetainEntry] = []
    for environment, env_block in environments.items():
        if environment not in known_environments:
            known = ", ".join(sorted(known_environments)) or "(none)"
            errors.append(
                f"backup.environments.{environment}: no fraise declares an "
                f"environment named {environment!r}, so the retention units "
                f"rendered for it would be installed on no host and never run. "
                f"Known environments: {known}"
            )
            continue
        if not isinstance(env_block, dict):
            errors.append(
                f"backup.environments.{environment}: expected a mapping, got "
                f"{type(env_block).__name__}"
            )
            continue
        raw_entries = env_block.get("retain")
        if raw_entries is None:
            continue
        if not isinstance(raw_entries, list):
            errors.append(
                f"backup.environments.{environment}.retain: expected a list of "
                f"entries, got {type(raw_entries).__name__}"
            )
            continue

        in_env: list[tuple[int, RetainEntry]] = []
        for index, raw in enumerate(raw_entries):
            entry = _parse_one_retain_entry(
                raw,
                environment=environment,
                index=index,
                default_user=default_user,
                errors=errors,
            )
            if entry is not None:
                in_env.append((index, entry))
        _reject_duplicate_names(in_env, environment, errors)
        parsed.extend(entry for _index, entry in in_env)

    if errors:
        listed = "\n".join(f"  - {e}" for e in errors)
        raise ValidationError(f"Invalid backup retention config:\n{listed}")
    return tuple(parsed)


def parse_timer_families(raw_systemd: Any) -> dict[str, bool]:
    """Parse and validate ``scaffold.systemd.timers`` (#341).

    Args:
        raw_systemd: The raw ``scaffold.systemd`` mapping, or anything else an
            operator wrote there.

    Returns:
        Every family in :data:`~fraisier.config.schema.TIMER_FAMILIES`, absent
        ones filled in as ``False``. Naming one timer says nothing about the
        rest.

    Raises:
        ValidationError: The section is not a mapping, names a family that does
            not exist, or gives one a non-boolean value. All problems are
            collected first, so one run names them all.

        Rejecting rather than ignoring is the point. An unknown key silently
        dropped is how an operator comes to believe they enabled a nightly
        backup that never runs — this area's signature failure, and the one
        #341 exists to stop reproducing. A truthy *string* is the same failure
        pointing the other way: YAML reads bare ``yes`` as ``True`` but quoted
        ``"yes"`` as a string, and coercing it would start a nightly
        ``pg_dump`` for someone who wrote something slightly wrong.
    """
    if not isinstance(raw_systemd, dict):
        return dict.fromkeys(TIMER_FAMILIES, False)

    raw = raw_systemd.get("timers")
    if raw is None:
        return dict.fromkeys(TIMER_FAMILIES, False)
    if not isinstance(raw, dict):
        raise ValidationError(
            f"scaffold.systemd.timers: expected a mapping of timer name to "
            f"true/false, got {type(raw).__name__}. Valid names: "
            f"{', '.join(sorted(TIMER_FAMILIES))}"
        )

    errors: list[str] = []
    for name, value in raw.items():
        if name not in TIMER_FAMILIES:
            errors.append(
                f"scaffold.systemd.timers.{name}: unknown timer. Valid names: "
                f"{', '.join(sorted(TIMER_FAMILIES))}"
            )
        elif not isinstance(value, bool):
            errors.append(
                f"scaffold.systemd.timers.{name}: expected true or false, got "
                f"{value!r}. Quote nothing here — YAML reads bare yes/no as "
                f"booleans, and a quoted string is not one."
            )

    if errors:
        listed = "\n".join(f"  - {e}" for e in errors)
        raise ValidationError(f"Invalid systemd timer config:\n{listed}")

    return {name: bool(raw.get(name, False)) for name in TIMER_FAMILIES}
