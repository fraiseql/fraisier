"""One reading of a PostgreSQL URL, libpq's, for every child fraisier starts.

A URL is parsed once into :class:`PgConn` and handed to a child as libpq's
``PG*`` environment variables, so nothing but non-secret arguments ever sits
on a child's argv. The parse follows libpq's rules as captured from libpq
itself: the netloc first, then the path, then the query in order, each later
value overwriting an earlier one; userinfo splits on the first ``@``; ``%XX``
is decoded strictly and ``+`` stays ``+``.

A URL that libpq would read differently from fraisier is refused rather than
guessed at: a keyword with no environment variable, ``service``, an unknown
keyword, a malformed escape, a second unencoded ``@``, a URL naming no
database.

Imports nothing from fraisier, so config validation can use it without an
import cycle.
"""

from __future__ import annotations

import functools
import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    import pydantic

#: libpq keyword → environment variable, from ``PQconndefaults()`` on libpq
#: 18. ``service`` is listed because libpq lists it; ``parse`` refuses it.
_KEYWORD_ENV: dict[str, str] = {
    "service": "PGSERVICE",
    "user": "PGUSER",
    "password": "PGPASSWORD",
    "passfile": "PGPASSFILE",
    "channel_binding": "PGCHANNELBINDING",
    "connect_timeout": "PGCONNECT_TIMEOUT",
    "dbname": "PGDATABASE",
    "host": "PGHOST",
    "hostaddr": "PGHOSTADDR",
    "port": "PGPORT",
    "client_encoding": "PGCLIENTENCODING",
    "options": "PGOPTIONS",
    "application_name": "PGAPPNAME",
    "sslmode": "PGSSLMODE",
    "sslnegotiation": "PGSSLNEGOTIATION",
    "sslcompression": "PGSSLCOMPRESSION",
    "sslcert": "PGSSLCERT",
    "sslkey": "PGSSLKEY",
    "sslcertmode": "PGSSLCERTMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "sslcrl": "PGSSLCRL",
    "sslcrldir": "PGSSLCRLDIR",
    "sslsni": "PGSSLSNI",
    "requirepeer": "PGREQUIREPEER",
    "require_auth": "PGREQUIREAUTH",
    "min_protocol_version": "PGMINPROTOCOLVERSION",
    "max_protocol_version": "PGMAXPROTOCOLVERSION",
    "ssl_min_protocol_version": "PGSSLMINPROTOCOLVERSION",
    "ssl_max_protocol_version": "PGSSLMAXPROTOCOLVERSION",
    "gssencmode": "PGGSSENCMODE",
    "krbsrvname": "PGKRBSRVNAME",
    "gsslib": "PGGSSLIB",
    "gssdelegation": "PGGSSDELEGATION",
    "target_session_attrs": "PGTARGETSESSIONATTRS",
    "load_balance_hosts": "PGLOADBALANCEHOSTS",
    "oauth_ca_file": "PGOAUTHCAFILE",
}
ENV_KEYWORD = {var: key for key, var in _KEYWORD_ENV.items()}

#: Keywords libpq 18 accepts that have no environment variable. A child could
#: only be given one on argv, so ``parse`` refuses them.
_NO_ENV = frozenset(
    {
        "fallback_application_name",
        "keepalives",
        "keepalives_idle",
        "keepalives_interval",
        "keepalives_count",
        "tcp_user_timeout",
        "sslpassword",
        "replication",
        "scram_client_key",
        "scram_server_key",
        "oauth_issuer",
        "oauth_client_id",
        "oauth_client_secret",
        "oauth_scope",
        "sslkeylogfile",
    }
)

#: The only ambient ``PG*`` variables a child keeps: operator-scoped defaults
#: (certificates, the password file, auth policy, timeouts, a label) that
#: cannot change which server, user, database or session the URL names.
#: Every other ``PG*`` is dropped, including ones libpq adds later.
OPERATOR_DEFAULTS = frozenset(
    {
        "PGSSLROOTCERT",
        "PGSSLCERT",
        "PGSSLKEY",
        "PGSSLCRL",
        "PGSSLCRLDIR",
        "PGPASSFILE",
        "PGREQUIREAUTH",
        "PGCONNECT_TIMEOUT",
        "PGAPPNAME",
    }
)

#: Variables that set transport security and nothing else. The allowlist
#: drops them, because an ambient value could weaken a URL that does not pin
#: them; but an operator who exported one meant a policy, so a TCP child they
#: would have reached is refused instead of connecting without it.
TRANSPORT_POLICY = frozenset(
    {
        "PGSSLMODE",
        "PGSSLCERTMODE",
        "PGSSLNEGOTIATION",
        "PGSSLMINPROTOCOLVERSION",
        "PGSSLMAXPROTOCOLVERSION",
        "PGGSSENCMODE",
        "PGCHANNELBINDING",
        "PGKRBSRVNAME",
        "PGGSSLIB",
    }
)

#: Variables libpq sends as startup settings, with no conninfo keyword: a
#: connection fraisier opens in process cannot pin them, so it refuses them.
#: A child drops them with every other ``PG*``.
SESSION_VARIABLES = frozenset({"PGTZ", "PGDATESTYLE", "PGGEQO"})

#: Exit status of a runner command refused by :func:`environment_refusal`.
TRANSPORT_REFUSED = 123

#: Keywords with no compiled default whose ``''`` libpq refuses: the value a
#: clean environment resolves each to, measured on libpq 18. An unset maximum
#: is derived from the minimum (:meth:`PgConn.unset_pins`).
_UNSET_DEFAULTS = {
    "sslcertmode": "allow",
    "min_protocol_version": "3.0",
    "max_protocol_version": "3.0",
}

_SCHEMES = ("postgresql://", "postgres://")

_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})?")


def decode(component: str) -> str:
    """Percent-decode *component* the way libpq does.

    ``%XX`` (two hex digits) is that byte, and the bytes are UTF-8. A ``%``
    not followed by two hex digits and ``%00`` are refused, as libpq refuses
    them. ``+`` is not a space.
    """
    out = bytearray()
    pos = 0
    for match in _ESCAPE.finditer(component):
        out += component[pos : match.start()].encode()
        if match.group(1) is None:
            # Not echoed: the component may be the password.
            msg = "invalid percent-encoded token: '%' must start a %XX escape"
            raise ValueError(msg)
        byte = int(match.group(1), 16)
        if byte == 0:
            msg = "forbidden value %00 in a percent-encoded value"
            raise ValueError(msg)
        out.append(byte)
        pos = match.end()
    out += component[pos:].encode()
    return out.decode()


def split_netloc(netloc: str) -> tuple[str, str]:
    """``(userinfo, hostport)``, split on the first ``@`` as libpq splits it.

    A second unencoded ``@`` is refused: libpq would read everything after
    the first as the host.
    """
    userinfo, at, hostport = netloc.partition("@")
    if not at:
        return "", netloc
    if "@" in hostport:
        msg = "a second '@' in the URL's netloc: percent-encode '@' as %40"
        raise ValueError(msg)
    return userinfo, hostport


def split_url(url: str) -> tuple[str, str, str, str] | None:
    """``(scheme, netloc, path, query)`` of *url*, cut where libpq cuts it.

    Only ``?`` and the first ``/`` delimit; a ``#`` is an ordinary character,
    as it is to libpq. ``None`` for anything but a PostgreSQL URL.
    """
    scheme = next((s for s in _SCHEMES if url.startswith(s)), None)
    if scheme is None:
        return None
    rest, _, query = url[len(scheme) :].partition("?")
    netloc, _, path = rest.partition("/")
    return scheme, netloc, path, query


def query_params(query: str) -> list[str]:
    """The ``&``-separated parameters of *query*; libpq ignores one trailing ``&``."""
    params = query.split("&") if query else []
    if len(params) > 1 and not params[-1]:
        params.pop()
    return params


def split_param(param: str) -> tuple[str, str]:
    """``(raw_key, raw_value)`` of one query parameter, which must have ``=``."""
    raw_key, eq, raw_value = param.partition("=")
    if not eq:
        # A key-less "password:secret" typo would otherwise be echoed.
        key = "<redacted>" if "password" in raw_key else raw_key
        msg = f'missing key/value separator "=" in URI query parameter: {key!r}'
        raise ValueError(msg)
    return raw_key, raw_value


def _host_port(entry: str) -> tuple[str, str]:
    """One ``host[:port]`` entry of a netloc, brackets stripped from IPv6."""
    if entry.startswith("["):
        host, bracket, rest = entry[1:].partition("]")
        if not bracket or (rest and not rest.startswith(":")):
            msg = "unterminated IPv6 address in the URL's host"
            raise ValueError(msg)
        return host, rest[1:]
    host, _, port = entry.partition(":")
    return decode(host), decode(port)


def _check_keyword(key: str) -> None:
    if key == "service":
        msg = (
            "URL query parameter 'service' is not supported: a service file "
            "outranks environment variables, so the URL's other values would "
            "lose to it"
        )
        raise ValueError(msg)
    if key in _NO_ENV:
        msg = (
            f"URL query parameter {key!r} has no libpq environment variable, so "
            "fraisier cannot pass it without putting it on argv"
        )
        raise ValueError(msg)
    if key not in _KEYWORD_ENV:
        msg = f'invalid URI query parameter: "{key}"'
        raise ValueError(msg)


def scrubbed(environ: Mapping[str, str]) -> dict[str, str]:
    """*environ* minus every ``PG*`` variable but :data:`OPERATOR_DEFAULTS`."""
    return {
        key: value
        for key, value in environ.items()
        if not key.startswith("PG") or key in OPERATOR_DEFAULTS
    }


def is_socket(pg_env: Mapping[str, str]) -> bool:
    """Whether a child with this connection env reaches only unix sockets.

    libpq applies no TLS or GSS encryption there. A host is a socket when it
    is empty (libpq's default socket) or a path (``/…``, or ``@…`` for an
    abstract one); a ``hostaddr`` always means TCP.
    """
    if pg_env.get("PGHOSTADDR"):
        return False
    hosts = pg_env.get("PGHOST", "").split(",")
    return all(not host or host.startswith(("/", "@")) for host in hosts)


def transport_refusal(
    environ: Mapping[str, str], pg_env: Mapping[str, str]
) -> str | None:
    """Why a child with connection env *pg_env* may not run in *environ*.

    ``None`` unless the child uses TCP and *environ* sets a
    :data:`TRANSPORT_POLICY` variable *pg_env* does not, whatever its value:
    the child would connect without it. The message names the URL fix.
    """
    if is_socket(pg_env):
        return None
    dropped = sorted(v for v in TRANSPORT_POLICY if v in environ and v not in pg_env)
    if not dropped:
        return None
    fix = "&".join(f"{ENV_KEYWORD[v]}={environ[v]}" for v in dropped)
    return (
        f"{', '.join(dropped)} is set in the environment, and fraisier no longer "
        f"passes it to database clients: put it in the URL (?{fix})"
    )


def environment_refusal(
    environ: Mapping[str, str], pg_env: Mapping[str, str]
) -> str | None:
    """Why a connection with env *pg_env* may not be made from *environ*.

    An ambient ``PGSERVICE``, whatever its value and whatever the URL: libpq
    reads it in process, where it cannot be dropped, and ``service=''`` names a
    service called ``""``. Otherwise :func:`transport_refusal`.
    """
    if "PGSERVICE" in environ:
        return (
            "PGSERVICE is set in the environment, and fraisier does not read "
            "service files: unset it, and put the connection in the URL"
        )
    return transport_refusal(environ, pg_env)


def in_process_refusal(environ: Mapping[str, str]) -> str | None:
    """Why a connection fraisier opens in process may not be made from *environ*.

    A :data:`SESSION_VARIABLES` variable, whatever its value: libpq sends it
    to the server, and an ambient value outranks even ``options``.
    """
    present = sorted(v for v in SESSION_VARIABLES if v in environ)
    if not present:
        return None
    return (
        f"{', '.join(present)} is set in the environment, and libpq sends it "
        f"to every connection fraisier opens in process, where it cannot be "
        f"dropped: unset it (a session default belongs to the role or the "
        f"database: ALTER ROLE … SET)"
    )


#: The keys of a confiture config that name a server a child may connect to.
CONFIG_URL_KEYS = ("database_url", "scratch_url")


class ConfigRefusedError(ValueError):
    """confiture refuses a config's settings; the message names file and fields."""


#: Where confiture 1.48 refuses a setting it removed (``extra_forbidden``).
_REMOVED_VIEW_HELPERS = ("migration", "view_helpers")


def refused_config_message(
    config_path: Path | str, exc: pydantic.ValidationError
) -> str:
    """Name the file and each refused field, never a value the file holds.

    pydantic's own text can carry the input, and a config's input includes its
    database URL, password and all.
    """
    locations = [tuple(str(part) for part in error["loc"]) for error in exc.errors()]
    fields = "; ".join(
        f"{'.'.join(loc)}: {error['msg']}"
        for loc, error in zip(locations, exc.errors(), strict=True)
    )
    message = f"{config_path}: confiture refuses this config ({fields})"
    if _REMOVED_VIEW_HELPERS in locations:
        message += (
            ". confiture 1.48 removed `migration.view_helpers`: remove "
            "`view_helpers:` from this file. A database whose migrations call "
            "confiture's view helpers needs them installed once, with "
            "`confiture install-helpers`"
        )
    return message


def configured_url(confiture_config: Path, key: str) -> str | None:
    """The URL a confiture child connects to for *key*, as confiture reads it.

    confiture expands ``${UPPER_NAME}`` in ``database_url`` and ``scratch_url``
    when a command connects with them (1.46, #813), so the text as written is
    not what the child uses. This reads the config through confiture's own
    ``Environment``, whose properties expand on read. ``None`` when confiture
    cannot read the config, which is left to the child to report, or when it
    names no such URL.

    Raises:
        ConfigRefusedError: confiture refuses the config's settings, as every
            command it runs with this file would.
        ValueError: confiture refuses to expand the URL (an unset variable, or
            an expansion that is not a PostgreSQL URL); its message names the
            variable, never the value.
    """
    import pydantic
    import yaml
    from confiture.config.environment import Environment
    from confiture.exceptions import ConfigurationError

    try:
        environment = Environment.from_file(confiture_config)
    except ConfigurationError as exc:
        cause = exc.__cause__
        # A setting confiture refuses is refused here; a field the file leaves
        # out (``database_url``) is the child's to report, as a missing file is.
        if isinstance(cause, pydantic.ValidationError) and any(
            error["type"] != "missing" for error in cause.errors()
        ):
            msg = refused_config_message(confiture_config, cause)
            raise ConfigRefusedError(msg) from None
        return None
    except OSError, TypeError, ValueError, yaml.YAMLError:
        return None
    try:
        url = getattr(environment, key)
    except ConfigurationError as exc:
        raise ValueError(str(exc)) from None
    return url if isinstance(url, str) else None


def config_child_env(
    confiture_config: Path, keys: tuple[str, ...] = ("database_url",)
) -> dict[str, str]:
    """The environment for a confiture child that reads its URLs from a config.

    :func:`scrubbed` ``os.environ`` and nothing else: a child may connect to
    more than one server the config names, so no one URL's
    :meth:`PgConn.pg_env` may fill another's gaps (a scratch server must never
    get the target's host or password). Each URL under *keys*, the ones this
    child connects to (:data:`CONFIG_URL_KEYS` for the drift gate's), is
    refused as a child of fraisier's own would be, as confiture expands it
    (:func:`configured_url`); a config confiture cannot read is left to the
    child to report.

    Raises:
        ValueError: a URL the config names, or the environment, is refused.
    """
    for key in keys:
        try:
            url = configured_url(confiture_config, key)
            if url is None:
                continue
            PgConn.parse(url).check_environment()
        except ConfigRefusedError:
            raise
        except ValueError as exc:
            msg = f"{confiture_config}: {key}: {exc}"
            raise ValueError(msg) from None
    refusal = environment_refusal(os.environ, {})
    if refusal:
        raise ValueError(refusal)
    return scrubbed(os.environ)


@functools.cache
def _pinned() -> dict[str, str]:
    """keyword → the value libpq uses when nothing sets it.

    One for every keyword the installed libpq reads from an environment
    variable, but ``service`` and :data:`OPERATOR_DEFAULTS`: ``''`` reads as
    unset, a compiled default is given as itself.
    """
    from psycopg import pq

    pinned = {}
    for option in pq.Conninfo.get_defaults():
        if not option.envvar:
            continue
        keyword = option.keyword.decode()
        if keyword == "service" or option.envvar.decode() in OPERATOR_DEFAULTS:
            continue
        compiled = option.compiled
        pinned[keyword] = (
            compiled.decode()
            if compiled is not None
            else _UNSET_DEFAULTS.get(keyword, "")
        )
    return pinned


@dataclass(frozen=True)
class PgConn:
    """A PostgreSQL URL as libpq reads it: keyword → decoded value."""

    params: Mapping[str, str] = field(repr=False)

    @classmethod
    def parse(cls, url: str) -> PgConn:
        """Parse *url* (``postgresql://`` or ``postgres://``) with libpq's rules.

        Raises:
            ValueError: naming what libpq would refuse or read differently.
                The message never contains the password.
        """
        parts = split_url(url)
        if parts is None:
            msg = (
                "not a PostgreSQL URL: expected postgresql://[user[:password]@]"
                "[host][:port]/dbname[?param=value&...]"
            )
            raise ValueError(msg)
        _, netloc, path, query = parts

        params: dict[str, str] = {}
        userinfo, hostport = split_netloc(netloc)
        if userinfo:
            user, colon, password = userinfo.partition(":")
            if user:
                params["user"] = decode(user)
            if colon:
                params["password"] = decode(password)
        if hostport:
            pairs = [_host_port(entry) for entry in hostport.split(",")]
            if any(host for host, _ in pairs):
                params["host"] = ",".join(host for host, _ in pairs)
            if any(port for _, port in pairs):
                params["port"] = ",".join(port for _, port in pairs)
        if path:
            params["dbname"] = decode(path)

        for param in query_params(query):
            raw_key, raw_value = split_param(param)
            key, value = decode(raw_key), decode(raw_value)
            if key == "ssl" and value == "true":
                key, value = "sslmode", "require"  # libpq's JDBC compatibility
            _check_keyword(key)
            params[key] = value

        if not params.get("dbname"):
            msg = "the URL names no database: add it as the path (…/dbname)"
            raise ValueError(msg)
        return cls(params)

    def pg_env(self) -> dict[str, str]:
        """Each parameter as the ``PG*`` variable libpq reads it from."""
        return {_KEYWORD_ENV[key]: value for key, value in self.params.items()}

    def check_environment(self, environ: Mapping[str, str] = os.environ) -> None:
        """Refuse what :func:`environment_refusal` refuses.

        Raises:
            ValueError: naming the variable and the fix.
        """
        refusal = environment_refusal(environ, self.pg_env())
        if refusal:
            raise ValueError(refusal)

    def check_in_process(self, environ: Mapping[str, str] = os.environ) -> None:
        """Refuse what :meth:`check_environment` and :func:`in_process_refusal` refuse.

        For a URL fraisier also connects to in process, checked before
        anything runs.

        Raises:
            ValueError: naming the variable and the fix.
        """
        self.check_environment(environ)
        refusal = in_process_refusal(environ)
        if refusal:
            raise ValueError(refusal)

    def child_env(self) -> dict[str, str]:
        """The environment for a child connecting with this URL.

        :func:`scrubbed` ``os.environ``, plus :meth:`pg_env`, which outranks
        the operator defaults it keeps.

        Raises:
            ValueError: :meth:`check_environment` refused it.
        """
        self.check_environment()
        return {**scrubbed(os.environ), **self.pg_env()}

    def unset_pins(self) -> dict[str, str]:
        """keyword → value for each :data:`_UNSET_DEFAULTS` keyword the URL
        leaves out and the installed libpq knows.

        libpq derives an unset ``max_protocol_version`` from the minimum:
        ``latest`` above 3.0, else 3.0 (measured on libpq 18); a fixed 3.0
        under a URL's 3.2 minimum would refuse to connect.
        """
        pins = {
            keyword: value
            for keyword, value in _pinned().items()
            if keyword in _UNSET_DEFAULTS and keyword not in self.params
        }
        if (
            "max_protocol_version" in pins
            and self.params.get("min_protocol_version", "3.0") != "3.0"
        ):
            pins["max_protocol_version"] = "latest"
        return pins

    def pinned_child_env(self) -> dict[str, str]:
        """:meth:`child_env` plus :meth:`unset_pins` as ``PG*`` variables.

        For a child environment a dependency also builds an in-process
        connection from, giving nothing for a variable the environment leaves
        out (confiture's ``RestoreOptions.env``). A child resolves these values
        anyway in a clean environment.

        Raises:
            ValueError: :meth:`check_environment` refused it.
        """
        pins = {_KEYWORD_ENV[k]: v for k, v in self.unset_pins().items()}
        return {**self.child_env(), **pins}

    def connect_kwargs(self) -> dict[str, str]:
        """Keyword arguments for an in-process ``psycopg`` connection.

        libpq fills every keyword a conninfo leaves out from ``os.environ``, so
        each one a child would not inherit is pinned (:func:`_pinned`) and the
        connection is the one a child given :meth:`child_env` makes. The
        startup settings no keyword can pin are refused instead
        (:func:`in_process_refusal`).

        Raises:
            ValueError: :meth:`check_in_process` refused it.
        """
        self.check_in_process()
        return {**_pinned(), **self.unset_pins(), **self.params}

    def conninfo(self) -> str:
        """:meth:`connect_kwargs` as one libpq conninfo string.

        Keyword arguments given to ``psycopg.connect`` beside it override it.

        Raises:
            ValueError: :meth:`connect_kwargs` refused it.
        """
        from psycopg.conninfo import make_conninfo

        return make_conninfo("", **self.connect_kwargs())

    def effective_sslmode(self) -> str:
        """The sslmode a child connects with, for an operator to read."""
        if is_socket(self.pg_env()):
            return "none (socket)"
        return self.params.get("sslmode", "prefer (no certificate check)")

    @property
    def host(self) -> str | None:
        return self.params.get("host")

    @property
    def port(self) -> int | None:
        """The port, or ``None`` when there is none or more than one host."""
        port = self.params.get("port")
        return int(port) if port and "," not in port else None

    @property
    def user(self) -> str | None:
        return self.params.get("user")

    @property
    def password(self) -> str | None:
        return self.params.get("password")

    @property
    def dbname(self) -> str:
        return self.params["dbname"]
