"""Configuration schema: dataclasses and constants for Fraisier.

This module contains all dataclass definitions and configuration constants.
It has no validation logic — just schema definitions.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fraisier.errors import ValidationError

_GIT_URL_RE = re.compile(
    r"^("
    r"https?://[^\s]+"
    r"|git@[\w.\-]+:[\w./-]+"
    r"|ssh://[^\s]+"
    r"|/[\w./-]+"
    r")$"
)

_VALID_STRATEGIES = {"rebuild", "restore_migrate", "migrate", "apply"}
_DEFAULT_TIMEOUT = 600  # 10 minutes


# Standard locations to search for fraises.yaml configuration file
def _config_search_locations() -> list[Path]:
    """Return config search locations, evaluated lazily so CWD is current."""
    return [
        Path.cwd() / "fraises.yaml",
        Path.cwd() / "config" / "fraises.yaml",
        Path("/opt/fraisier/fraises.yaml"),
        Path(__file__).parent.parent.parent / "fraises.yaml",
    ]


# Kept for backward compatibility (used by daemon.py for display purposes).
CONFIG_SEARCH_LOCATIONS = _config_search_locations()
_UNIT_NAME_RE = re.compile(r"^[a-zA-Z0-9._\-@\\]+$")

# snake_case -> systemd PascalCase mapping for security directives
SECURITY_DIRECTIVE_MAP: dict[str, str] = {
    "no_new_privileges": "NoNewPrivileges",
    "protect_system": "ProtectSystem",
    "protect_home": "ProtectHome",
    "private_tmp": "PrivateTmp",
    "private_devices": "PrivateDevices",
    "protect_kernel_tunables": "ProtectKernelTunables",
    "protect_kernel_modules": "ProtectKernelModules",
    "protect_control_groups": "ProtectControlGroups",
    "restrict_address_families": "RestrictAddressFamilies",
    "system_call_filter": "SystemCallFilter",
    "protect_clock": "ProtectClock",
    "restrict_namespaces": "RestrictNamespaces",
    "restrict_realtime": "RestrictRealtime",
    "restrict_suid_sgid": "RestrictSUIDSGID",
    "lock_personality": "LockPersonality",
    "memory_deny_write_execute": "MemoryDenyWriteExecute",
    "remove_ipc": "RemoveIPC",
    "private_users": "PrivateUsers",
    "protect_hostname": "ProtectHostname",
    "protect_kernel_logs": "ProtectKernelLogs",
}

DEFAULT_SECURITY: dict[str, str | bool] = {
    "no_new_privileges": True,
    "protect_system": "strict",
    "protect_home": True,
    "private_tmp": True,
    "private_devices": True,
    "protect_kernel_tunables": True,
    "protect_kernel_modules": True,
    "protect_control_groups": True,
    "restrict_address_families": "AF_INET AF_INET6 AF_UNIX",
    "system_call_filter": "~@clock @debug @module @mount @obsolete @reboot @swap",
}

# Valid memory size pattern (e.g., "4G", "512M", "2T")
_MEMORY_SIZE_RE = re.compile(r"^\d+[KMGT]$")

_VALID_SERVICE_TYPES = {
    "simple",
    "exec",
    "forking",
    "oneshot",
    "dbus",
    "notify",
    "notify-reload",
    "idle",
}


@dataclass
class ServiceConfig:
    """Per-environment systemd service configuration."""

    service_name: str | None = None
    user: str | None = None
    group: str | None = None
    port: int | None = None
    workers: int = 1
    exec: str | None = None
    type: str = "exec"
    server_type: str = "uvicorn"  # "uvicorn" or "gunicorn"
    watchdog_sec: str | None = None  # e.g., "30s", "5m"
    exec_start_pre: list[str] = field(default_factory=list)
    memory_max: str | None = None
    memory_high: str | None = None
    cpu_quota: str | None = None
    runtime_directory: str | None = None
    runtime_directory_mode: str | None = None
    logs_directory: str | None = None
    logs_directory_mode: str | None = None
    environment_file: str | None = None
    credentials: dict[str, str] = field(default_factory=dict)
    environment: dict[str, str] = field(default_factory=dict)
    security: dict[str, str | bool] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.service_name is not None and not _UNIT_NAME_RE.match(self.service_name):
            raise ValidationError(
                f"service.service_name contains invalid characters: "
                f"{self.service_name!r}",
            )
        if self.port is not None and not (1 <= self.port <= 65535):
            raise ValidationError(
                f"service.port must be 1-65535, got {self.port}",
            )
        if self.type not in _VALID_SERVICE_TYPES:
            raise ValidationError(
                f"service.type must be one of {sorted(_VALID_SERVICE_TYPES)}, "
                f"got {self.type!r}",
            )
        # server_type is informational and not currently validated
        # watchdog_sec validation delegated to systemd at runtime
        for size_field in ("memory_max", "memory_high"):
            val = getattr(self, size_field)
            if val is not None and not _MEMORY_SIZE_RE.match(val):
                raise ValidationError(
                    f"service.{size_field} must match \\d+[KMGT], got {val!r}",
                )
        for cred_name, cred_path in self.credentials.items():
            if not cred_path.startswith("/"):
                raise ValidationError(
                    f"service.credentials.{cred_name} must be an absolute path, "
                    f"got {cred_path!r}",
                )
        # Reject newlines in environment variable names and values — they
        # would inject extra directives into the rendered systemd unit.
        for key, val in self.environment.items():
            if "\n" in key:
                raise ValidationError(
                    f"Newline in environment variable name: {key!r}",
                )
            if "\n" in str(val):
                raise ValidationError(
                    f"Newline in environment variable value for {key!r}",
                )
        # Validate exec command to prevent shell metacharacter injection
        if self.exec is not None:
            _SHELL_META_RE = re.compile(r"[;|&`$()]")
            if _SHELL_META_RE.search(self.exec):
                raise ValidationError(
                    f"Shell metacharacter detected in service.exec: {self.exec!r}",
                )

    @property
    def resolved_security(self) -> dict[str, str | bool]:
        """Return merged security directives (user overrides on top of defaults)."""
        merged = {**DEFAULT_SECURITY}
        merged.update(self.security)
        return merged

    @classmethod
    def from_env_dict(cls, env: dict[str, Any]) -> ServiceConfig:
        """Parse ServiceConfig from an environment dict.

        Supports both nested ``service:`` key and legacy flat fields.
        The nested ``service:`` key takes precedence.
        """
        svc = env.get("service", {}) or {}

        # Legacy flat-field mapping (only used when service: key doesn't set them)
        def _get(key: str, legacy_key: str | None = None, default: Any = None) -> Any:
            val = svc.get(key)
            if val is not None:
                return val
            if legacy_key:
                val = env.get(legacy_key)
                if val is not None:
                    return val
            return default

        return cls(
            service_name=svc.get("service_name"),
            user=svc.get("user"),
            group=svc.get("group"),
            port=_get("port"),
            workers=_get("workers", "worker_count", 1),
            exec=_get("exec", "exec_command"),
            type=svc.get("type", "exec"),
            server_type=svc.get("server_type", "uvicorn"),
            watchdog_sec=svc.get("watchdog_sec"),
            exec_start_pre=svc.get("exec_start_pre", []),
            memory_max=_get("memory_max", "memory_max"),
            memory_high=svc.get("memory_high"),
            cpu_quota=svc.get("cpu_quota"),
            runtime_directory=svc.get("runtime_directory"),
            runtime_directory_mode=svc.get("runtime_directory_mode"),
            logs_directory=svc.get("logs_directory"),
            logs_directory_mode=svc.get("logs_directory_mode"),
            environment_file=svc.get("environment_file"),
            credentials=svc.get("credentials", {}),
            environment=svc.get("environment", {}),
            security=svc.get("security", {}),
        )


@dataclass
class RestrictedPath:
    """Nginx restricted path with allow/deny rules."""

    path: str
    allow: list[str] = field(default_factory=lambda: ["127.0.0.1"])
    deny: str = "all"


def _process_cors_origin(origin: dict[str, str]) -> str:
    """Process a CORS origin dict into nginx regex pattern.

    Args:
        origin: Dict with 'pattern' and 'type' keys

    Returns:
        Nginx regex pattern string
    """
    pattern = origin["pattern"]
    origin_type = origin.get("type", "literal")

    if origin_type == "regex":
        # Raw regex, no processing
        return pattern
    elif origin_type == "wildcard":
        # Escape literal dots first, then convert * to [^.]+ and add anchors.
        # [^.]+ matches exactly one subdomain label (no dots allowed inside).
        pattern = re.sub(r"(?<!\\)\.(?![*+?{])", r"\\.", pattern)
        pattern = re.sub(r"\*", r"[^.]+", pattern)
        return f"^{pattern}$"
    elif origin_type == "literal":
        # Just escape dots
        return re.sub(r"(?<!\\)\.(?![*+?])", r"\\.", pattern)
    else:
        raise ValueError(f"Unknown CORS origin type: {origin_type}")


@dataclass
class NginxEnvConfig:
    """Per-environment nginx configuration."""

    server_name: str | None = None
    ssl_cert: str | None = None
    ssl_key: str | None = None
    cors_origins: list[dict[str, str]] = field(default_factory=list)
    restricted_paths: list[RestrictedPath] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.ssl_cert and not self.ssl_key:
            raise ValidationError(
                "nginx.ssl_cert requires nginx.ssl_key to also be set",
            )
        if self.ssl_key and not self.ssl_cert:
            raise ValidationError(
                "nginx.ssl_key requires nginx.ssl_cert to also be set",
            )

    @property
    def cors_origins_escaped(self) -> list[str]:
        """Return CORS origins processed for nginx regex."""
        return [_process_cors_origin(o) for o in self.cors_origins]

    @classmethod
    def from_env_dict(cls, env: dict[str, Any]) -> NginxEnvConfig | None:
        """Parse NginxEnvConfig from an environment dict.

        Returns None if no ``nginx:`` key is present.
        """
        raw = env.get("nginx")
        if not raw or not isinstance(raw, dict):
            return None

        restricted = []
        for item in raw.get("restricted_paths", []):
            if isinstance(item, str):
                restricted.append(RestrictedPath(path=item))
            elif isinstance(item, dict):
                restricted.append(
                    RestrictedPath(
                        path=item["path"],
                        allow=item.get("allow", ["127.0.0.1"]),
                        deny=item.get("deny", "all"),
                    )
                )

        return cls(
            server_name=raw.get("server_name"),
            ssl_cert=raw.get("ssl_cert"),
            ssl_key=raw.get("ssl_key"),
            cors_origins=raw.get("cors_origins", []),
            restricted_paths=restricted,
        )


TIMER_FAMILIES: dict[str, str] = {
    "backup": (
        "a nightly pg_dump | gzip of every local database into "
        "/var/backups/{project}, pruned after 30 days"
    ),
    "deploy_checker": (
        "a poll of every fraise and environment every "
        "health.deploy_poll_interval_seconds, deploying the ones whose "
        "branch has moved"
    ),
    "restore_staging": (
        "a nightly restore of each restore_migrate staging database from the "
        "production backup, overwriting it"
    ),
}
"""The timer families `scaffold.systemd.timers` can switch on, and what each does.

The description is what an operator reads before deciding, so it states what
turning the family on *starts happening*, not what the unit is called — the
reporting already prints the unit name beside it. `{project}` is substituted at
use.

One authority, read by the loader's validation, by the artifact classifier that
turns a family into a ``Disposition``, and by the operator-facing reporting. The
keys are stable identifiers, deliberately not the rendered unit filenames: a
filename derived in a second place is the drift this codebase keeps closing
(#323, #325, #337).
"""


@dataclass
class SystemdScaffoldConfig:
    """Systemd scaffold options."""

    security_hardening: bool = True
    memory_max_default: str = "4G"
    timers: dict[str, bool] = field(
        default_factory=lambda: dict.fromkeys(TIMER_FAMILIES, False)
    )
    """Which copied timers this host enables. Every family defaults to off.

    `install.sh` copies timer units and, before #341, enabled none of them —
    not as a decision but as the absence of one, which is why three broken
    units went unobserved for the project's history. Off-by-default keeps the
    upgrade path inert; what changes is that the state is now declared, and
    `install.sh` and `doctor` report the ones they left alone.
    """


@dataclass
class NginxScaffoldConfig:
    """Nginx scaffold options."""

    ssl_provider: str = "letsencrypt"
    cors_origins: list[dict[str, str]] = field(default_factory=list)
    rate_limit: str = "10r/s"
    restricted_paths: list[str] = field(default_factory=list)
    webhook_port: int = 8080
    gateway_fraise: str | None = None
    brotli: bool = True
    """Compress API responses with brotli as well as gzip (#500).

    Needs nginx's brotli module (``libnginx-mod-http-brotli-filter``), which
    ``install.sh`` installs; ``false`` on a host that cannot have it.
    """

    @property
    def cors_origins_escaped(self) -> list[str]:
        """Return CORS origins processed for nginx regex."""
        return [_process_cors_origin(o) for o in self.cors_origins]


@dataclass
class GithubActionsScaffoldConfig:
    """GitHub Actions scaffold options."""

    python_versions: list[str] = field(default_factory=lambda: ["3.12"])
    test_command: str = "uv run pytest"
    lint_command: str = "uv run ruff check"
    format_command: str = "uv run ruff format --check"


@dataclass
class PostgresLoggingConfig:
    """PostgreSQL logging configuration for conf.d snippet."""

    log_min_duration_statement: str | None = None
    log_statement: str | None = None
    log_connections: bool | None = None
    log_line_prefix: str = "'%m [%p] %q%u@%d '"
    log_min_error_statement: str = "error"
    log_error_verbosity: str = "default"
    deadlock_timeout: str = "1s"
    log_lock_waits: bool = True
    log_rotation_age: str = "1d"
    log_rotation_size: str = "100MB"


PG_LOG_ENV_DEFAULTS: dict[str, dict[str, str | bool]] = {
    "development": {
        "log_min_duration_statement": "100",
        "log_statement": "all",
        "log_connections": True,
    },
    "staging": {
        "log_min_duration_statement": "250",
        "log_statement": "ddl",
        "log_connections": False,
    },
    "production": {
        "log_min_duration_statement": "500",
        "log_statement": "ddl",
        "log_connections": False,
    },
}


@dataclass
class SyncPair:
    """A source→target branch pair for scaffold-generated sync scripts."""

    source: str
    target: str
    prefer_source: bool = False


@dataclass
class ScaffoldConfig:
    """Parsed scaffold: section from fraises.yaml."""

    output_dir: str = "scripts/generated"
    state_dir: str = ""
    deploy_user: str = "fraisier"
    config_path: str = "/opt/fraisier/fraises.yaml"
    deploy_environment_file: str | None = None
    template_dir: str | None = None
    #: A group whose members may also trigger deploys through the deploy
    #: sockets (e.g. a web application's ``www-data``). None: the deploy user
    #: alone (socket mode 0600).
    deploy_socket_allowed_group: str | None = None
    systemd: SystemdScaffoldConfig = field(default_factory=SystemdScaffoldConfig)
    nginx: NginxScaffoldConfig = field(default_factory=NginxScaffoldConfig)
    github_actions: GithubActionsScaffoldConfig = field(
        default_factory=GithubActionsScaffoldConfig
    )
    postgresql: PostgresLoggingConfig = field(default_factory=PostgresLoggingConfig)
    sync: list[SyncPair] = field(default_factory=list)

    @property
    def config_dir(self) -> str:
        """Parent directory of config_path."""
        return str(Path(self.config_path).parent)


_VALID_LOCK_BACKENDS = {"file", "database"}


@dataclass
class DeploymentConfig:
    """Parsed deployment: section from fraises.yaml."""

    lock_dir: str = "/run/fraisier"
    lock_backend: str = "file"
    lock_db_path: str = "/var/lib/fraisier/locks.db"
    status_file: str = "deployment_status.json"
    deploy_user: str = "fraisier"
    strategies: dict[str, str] = field(default_factory=dict)
    timeouts: dict[str, int] = field(default_factory=dict)

    def get_strategy(self, environment: str) -> str | None:
        """Get deployment strategy for an environment."""
        return self.strategies.get(environment)

    def get_timeout(self, environment: str) -> int:
        """Get timeout for an environment, with fallback to default."""
        return self.timeouts.get(environment, _DEFAULT_TIMEOUT)


@dataclass
class HealthResponseConfig:
    """Security omission rules for health response."""

    include_version: bool = True
    include_schema_hash: bool = True
    include_response_time: bool = True
    include_database: bool = False
    include_environment: bool = False
    include_commit: bool = False
    include_migration: bool = False


@dataclass
class HealthConfig:
    """Parsed health: section from fraises.yaml."""

    startup_timeout_seconds: int = 120

    deploy_poll_interval_seconds: int = 60
    """`OnUnitActiveSec=` on `deploy-checker.timer`, and nothing else.

    Defaulted to 5 until #341, which is a plausible number for polling a
    socket and an implausible one for a timer that git-fetches every fraise
    and environment on the host. It went unnoticed because the unit it
    configures has never been enabled anywhere. An explicit value is still
    honoured as written — this is a default, not a floor.
    """
    endpoints: list[str] = field(default_factory=lambda: ["/health"])
    response: HealthResponseConfig = field(default_factory=HealthResponseConfig)
    version_field: str = "version"
    migration_field: str = "migration"


@dataclass
class ShipCheckConfig:
    """A single check in the ship pipeline."""

    name: str
    command: list[str]
    phase: str  # "fix", "validate", "test"
    triggers: list[str] | None = None
    timeout: int = 60


@dataclass
class BackupHookConfig:
    """``database.hooks.backup``: confiture's ``BackupHook``, before each migration.

    The fields besides ``enabled`` are confiture's ``BackupConfig``; fraisier
    supplies its ``env``, the child environment of ``database_url``.
    """

    enabled: bool = False
    backup_dir: str = "/var/backups/fraisier"
    database_url: str = ""
    max_backups: int = 10
    compression: str | None = None  # confiture's default: zstd


@dataclass(frozen=True)
class RetainEntry:
    """One backup corpus a host *receives*, and how long it keeps it (#339).

    Distinct from :class:`BackupHookConfig`, which describes a backup this
    host *produces*. A received corpus has no owning fraise — it arrives by
    rsync from somewhere else — which is why the units rendered from it gate
    on ``_env_active`` rather than ``_scope_active`` (#336 decision 4).

    Every field here reaches a systemd unit file verbatim, so all of them
    are validated at config load rather than at render time; see
    :func:`fraisier.config._validation.parse_retain_entries`.
    """

    environment: str
    """The receiving environment. Half of the unit's ExecStart selector."""

    name: str
    """The other half. Defaults to the basename of :attr:`dir`.

    Explicit rather than hash-disambiguated: two entries sharing a basename
    are a config error naming both, so a unit name never changes silently
    underneath an operator.
    """

    dir: str
    schedule: str
    retention_days: int
    match: str = "*.dump"
    keep_minimum: int = 3
    user: str = "fraisier"

    min_free_gb: int | None = None
    """Free space this corpus's volume needs, or ``None`` for no threshold (#344).

    On the ``retain`` entry rather than under ``backup:`` because a threshold is
    a property of a volume and each entry names its own directory; two corpora
    on different disks need different numbers, and a global would be wrong for
    at least one of them.

    Retention bounds the corpus in the steady state and that is not the same as
    alarming on the disk: the policy can be correct and the volume still fill
    because something else on it grew, and ``keep_minimum`` deliberately refuses
    to delete below a floor, so a stalled producer plus a full disk is a state
    retention will not resolve. ``None`` means no threshold — which every config
    written before this field is — so nothing new fails on upgrade.
    """

    @property
    def retention_hours(self) -> int:
        """What :func:`fraisier.dbops.backup.cleanup_old_backups` takes.

        The config surface speaks days because a retention policy for a
        nightly corpus is written in days; the primitive speaks hours
        because the pre-migration gate needs sub-day precision.
        """
        return self.retention_days * 24


@dataclass
class AuditHookConfig:
    """``database.hooks.audit``: confiture's ``AuditHook``, after each migration.

    The fields besides ``enabled`` are confiture's ``AuditConfig``; fraisier
    supplies its ``connection_factory``, which opens ``database_url`` pinned.
    """

    enabled: bool = False
    database_url: str = ""
    signing_key: str = ""
    environment: str = "unknown"


@dataclass
class SlackHookConfig:
    """Configuration for Slack notification hook."""

    enabled: bool = False
    webhook_url: str = ""
    channel: str = "#deployments"
    mention_on_failure: str = ""  # e.g., "@engineering"


@dataclass
class DiscordHookConfig:
    """Configuration for Discord notification hook."""

    enabled: bool = False
    webhook_url: str = ""
    mention_on_failure: str = ""  # e.g., "@engineering"


@dataclass
class TeamsHookConfig:
    """Configuration for Microsoft Teams notification hook."""

    enabled: bool = False
    webhook_url: str = ""
    mention_on_failure: str = ""  # e.g., "@engineering"


@dataclass
class EmailHookConfig:
    """Configuration for email notification hook."""

    enabled: bool = False
    smtp_host: str = "localhost"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    from_email: str = ""
    to_emails: list[str] = field(default_factory=list)
    subject_prefix: str = "[Fraisier]"


@dataclass
class GenericNotificationHookConfig:
    """Configuration for custom notification hooks."""

    type: str = ""  # e.g., "slack", "discord", "teams", "email", "custom"
    enabled: bool = False
    config: dict[str, Any] = field(default_factory=dict)


@dataclass
class NotificationHooksConfig:
    """Configuration for multiple notification hooks."""

    slack: SlackHookConfig = field(default_factory=SlackHookConfig)
    discord: DiscordHookConfig = field(default_factory=DiscordHookConfig)
    teams: TeamsHookConfig = field(default_factory=TeamsHookConfig)
    email: EmailHookConfig = field(default_factory=EmailHookConfig)
    custom: list[GenericNotificationHookConfig] = field(default_factory=list)


@dataclass
class MigrationHooksConfig:
    """Configuration for migration hooks."""

    backup: BackupHookConfig = field(default_factory=BackupHookConfig)
    audit: AuditHookConfig = field(default_factory=AuditHookConfig)
    notifications: NotificationHooksConfig = field(
        default_factory=NotificationHooksConfig
    )


@dataclass
class ShipConfig:
    """Parsed ship: section from fraises.yaml."""

    checks: list[ShipCheckConfig] = field(default_factory=list)
    pr_base: str | None = None
    parallel: bool = True
    auto_merge: bool = False
    merge_method: str = "squash"
    #: Tag the commit that lands each shipped version as ``v<version>``.
    tag: bool = True
    #: After pushing a tag, create its GitHub Release (``gh release create``).
    #: Off by default: many projects already release from a tag-push workflow.
    github_release: bool = False


@dataclass
class PreflightConfig:
    """Configuration for migration preflight checks.

    Preflight runs pending migrations against a schema-only copy of the backup
    before the expensive full ``pg_restore``. Failures abort deployment before
    any destructive operations — the original database is never touched.

    Attributes:
        enabled: Whether to run migration preflight (default ``True``).
        timeout_seconds: Maximum wall-clock time for the entire preflight run.
    """

    enabled: bool = True
    timeout_seconds: int = 120


@dataclass
class ZFSConfig:
    """ZFS configuration for deployment environments."""

    enabled: bool = False
    pool: str | None = None
    data_dataset: str | None = None
    snapshot_prefix: str = "snap"
    clone_prefix: str = "clone"
    max_snapshot_age_days: int = 7
    snapshot_retention: int = 10

    def __post_init__(self) -> None:
        """Validate ZFS configuration after initialization."""
        if self.enabled:
            if not self.pool:
                raise ValidationError("ZFS pool is required when ZFS is enabled")
            if not self.data_dataset:
                raise ValidationError(
                    "ZFS data_dataset is required when ZFS is enabled"
                )

            # Validate prefix format (alphanumeric + underscore only)
            prefix_pattern = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
            if not prefix_pattern.match(self.snapshot_prefix):
                raise ValidationError(
                    f"ZFS snapshot_prefix '{self.snapshot_prefix}' must contain only "
                    "alphanumeric characters and underscores"
                )
            if not prefix_pattern.match(self.clone_prefix):
                raise ValidationError(
                    f"ZFS clone_prefix '{self.clone_prefix}' must contain only "
                    "alphanumeric characters and underscores"
                )

            # Validate numeric fields
            if self.max_snapshot_age_days <= 0:
                raise ValidationError("ZFS max_snapshot_age_days must be positive")
            if self.snapshot_retention <= 0:
                raise ValidationError("ZFS snapshot_retention must be positive")

    @property
    def full_dataset_path(self) -> str:
        """Get the full dataset path (pool + data_dataset)."""
        if not self.pool or not self.data_dataset:
            return ""
        return f"{self.pool}/{self.data_dataset}"

    @property
    def pool_path(self) -> str:
        """Get the pool path."""
        return self.pool or ""
