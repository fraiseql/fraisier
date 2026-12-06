"""Root-privileged unit-installer helper via Unix socket (socket-activated).

Receives a manifest of file-install operations + systemctl post-actions over
a Unix socket. Performs allowlist + symlink-escape validation, flock-protected
execution, per-op + overall timeouts, optional marker-file writes.

See ``fraisier.unit_installer_protocol`` for the wire format. SO_PEERCRED
enforcement delegates to ``fraisier._peer_creds``.

The daemon half of the unit-installer helper (#240). Consumed by the
``apply_unit_diffs_via_helper`` client in ``fraisier.scheduled_install``;
lifecycle managed by the scaffold renderer
(``fraisier-<project>-<env>-unit-installer.{socket,service}``).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import logging
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

from fraisier._peer_creds import check_peer_creds, extract_deploy_uid
from fraisier.helper_version import VersionWatch, serve_until_stale
from fraisier.root_policy import RootPolicy, RootPolicyError, load_policy, policy_path
from fraisier.unit_installer_protocol import (
    Allowlist,
    AllowlistEntry,
    DaemonReloadAction,
    DisableNowAction,
    EnableNowAction,
    InstallFileOp,
    Manifest,
    ManifestRejected,
    MarkerMeta,
    PostAction,
    StopAction,
    WriteMarkerOp,
    parse_manifest,
    render_response,
    validate_manifest,
)
from fraisier.unit_validator import check_app_unit_name, validate_unit

_SYSTEMCTL = "/usr/bin/systemctl"
_DAEMON_RELOAD_TIMEOUT = 30
_ENABLE_NOW_TIMEOUT = 60
_DISABLE_NOW_TIMEOUT = 60
_STOP_TIMEOUT = 60

# Wall-clock cap on overall manifest execution (cycle 4.9). Checked between
# ops + post-actions. Per-op subprocess timeouts (above) bound each individual
# call; this cap defends against many-small-ops manifests running away.
_MANIFEST_TIMEOUT = 300

_DEFAULT_LOCK_DIR = Path("/var/lib/fraisier/locks")


class _ManifestTimedOut(Exception):
    """Raised when wall-clock execution exceeds ``_MANIFEST_TIMEOUT``."""


class _LockBusy(Exception):
    """Raised when the per-helper flock is held by another manifest."""


logger = logging.getLogger(__name__)

# One byte over the protocol cap so we can detect oversize.
_MAX_READ_BYTES = 1024 * 1024 + 1
_INSTALL_FILE_MODE = 0o644
_MARKER_FILE_MODE = 0o600


@dataclass(frozen=True)
class ResolvedAllowlist:
    """Frozen snapshot of allowlist prefixes resolved at helper startup.

    The execute layer compares ``Path.resolve()`` results against this
    snapshot — not against the protocol-level ``Allowlist.entries[i].
    dest_prefix.resolve()``. If an attacker flips a dest-prefix directory
    into a symlink between validate and execute, the live ``resolve``
    would follow it; the snapshot remembers where the prefix pointed at
    startup and refuses to write elsewhere (cycle 4.5).

    ``dest_prefix_ids`` carries the ``(st_dev, st_ino)`` of each
    ``dest_prefix`` at snapshot time. The execute layer ``fstat``s the
    directory it actually opens and rejects mismatches — closing the
    last residual TOCTOU window (someone unlinks the dest_prefix and
    re-creates a fresh directory at the same path between resolve and
    open). Paired with ``openat`` + ``O_NOFOLLOW`` on every file open,
    the helper writes nothing without proof that the on-disk object is
    the same inode it validated.
    """

    dest_prefixes: tuple[Path, ...]
    source_prefixes: tuple[Path, ...]
    dest_prefix_ids: tuple[tuple[int, int], ...]
    source_prefix_ids: tuple[tuple[int, int], ...]


def _resolve_allowlist(allowlist: Allowlist) -> ResolvedAllowlist:
    """Resolve every prefix once; snapshot defends against TOCTOU flips."""
    dest_paths = tuple(e.dest_prefix.resolve(strict=True) for e in allowlist.entries)
    source_paths = tuple(
        e.source_prefix.resolve(strict=True) for e in allowlist.entries
    )
    dest_ids = tuple((p.stat().st_dev, p.stat().st_ino) for p in dest_paths)
    source_ids = tuple((p.stat().st_dev, p.stat().st_ino) for p in source_paths)
    return ResolvedAllowlist(
        dest_prefixes=dest_paths,
        source_prefixes=source_paths,
        dest_prefix_ids=dest_ids,
        source_prefix_ids=source_ids,
    )


# ---------------------------------------------------------------------------
# Manifest read + dispatch
# ---------------------------------------------------------------------------


def _read_manifest_bytes(conn: socket.socket) -> bytes:
    """Drain ``conn`` up to ``_MAX_READ_BYTES`` and return the first JSON line."""
    buf = bytearray()
    while len(buf) < _MAX_READ_BYTES:
        chunk = conn.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if b"\n" in buf:
            return bytes(buf.split(b"\n", 1)[0]) + b"\n"
    return bytes(buf)


def _no_policy() -> RootPolicy:
    raise RootPolicyError(
        "the unit-installer has no root policy to judge units against; "
        "run `sudo fraisier scaffold-install` as an operator"
    )


#: How the running helper reads its root policy. ``main`` points it at
#: ``/etc/fraisier/<project>/root-policy.json``; until then it refuses.
_policy_loader: Callable[[], RootPolicy] = _no_policy


def _judge_sources(
    manifest: Manifest,
    *,
    resolved: ResolvedAllowlist,
    policy: RootPolicy,
) -> dict[int, bytes]:
    """Read every unit the manifest installs, once, and judge it (#433).

    Every op is judged before any is written, and the bytes returned here are
    the bytes written: a second read would let the deploy user swap the file
    between the judgement and the copy.
    """
    contents: dict[int, bytes] = {}
    reasons: list[str] = []
    own_units = {
        Path(op.dest_path).name
        for op in manifest.operations
        if isinstance(op, InstallFileOp)
    }
    for index, op in enumerate(manifest.operations):
        if not isinstance(op, InstallFileOp):
            continue
        name = Path(op.dest_path).name
        data = _read_source(op.source_path, resolved)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            reasons.append(f"op {index} {name}: [syntax] the file is not UTF-8")
            continue
        refusals = [
            r
            for r in (
                check_app_unit_name(name, policy),
                *validate_unit(name, text, policy, own_units=own_units),
            )
            if r is not None
        ]
        reasons += [f"op {index} {name}: {r}" for r in refusals]
        contents[index] = data
    if reasons:
        raise ManifestRejected(
            "refused by the root policy's unit allowlist:\n" + "\n".join(reasons)
        )
    return contents


def _handle_manifest(
    conn: socket.socket,
    *,
    allowlist: Allowlist,
    resolved: ResolvedAllowlist,
    lock_path: Path | None = None,
    policy_loader: Callable[[], RootPolicy] | None = None,
) -> None:
    """Read one manifest, validate, execute, write structured response.

    The whole execution runs under a non-blocking flock at ``lock_path``;
    if another manifest is in flight the response is ``{"status": "busy"}``.
    """
    raw = _read_manifest_bytes(conn)
    try:
        manifest = parse_manifest(raw)
    except ManifestRejected as exc:
        conn.sendall(render_response("rejected", reason=str(exc)))
        return
    try:
        validate_manifest(manifest, allowlist)
        policy = (policy_loader or _policy_loader)()
        contents = _judge_sources(manifest, resolved=resolved, policy=policy)
    except (ManifestRejected, RootPolicyError) as exc:
        conn.sendall(render_response("rejected", reason=str(exc)))
        return
    try:
        with _flock_or_busy(lock_path):
            try:
                response = _execute_manifest(
                    manifest, resolved=resolved, contents=contents
                )
            except ManifestRejected as exc:
                # Mid-flight TOCTOU rejection (cycle 4.5). Any already-written
                # ops in this manifest do NOT roll back — consistent with
                # error-loud semantics shared with apply_unit_diffs.
                conn.sendall(render_response("rejected", reason=str(exc)))
                return
            except _ManifestTimedOut as exc:
                conn.sendall(render_response("timeout", reason=str(exc)))
                return
    except _LockBusy:
        conn.sendall(render_response("busy", reason="concurrent manifest in flight"))
        return
    conn.sendall(response)


@contextlib.contextmanager
def _flock_or_busy(lock_path: Path | None) -> Iterator[None]:
    """Acquire a non-blocking flock at ``lock_path``.

    ``lock_path=None`` skips locking entirely — used by tests that don't
    exercise the concurrency boundary. Production always passes a real path.
    """
    if lock_path is None:
        yield
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _LockBusy from exc
        yield
    finally:
        os.close(fd)  # closing the fd releases the flock


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _execute_manifest(
    manifest: Manifest,
    *,
    resolved: ResolvedAllowlist,
    contents: dict[int, bytes] | None = None,
) -> bytes:
    """Apply each op then each post-action in order. Returns a structured response.

    Wall-clock checked between each op + post-action. Exceeding
    ``_MANIFEST_TIMEOUT`` raises ``_ManifestTimedOut``; the caller (handler)
    converts it to a ``{"status": "timeout"}`` response.
    """
    start = time.monotonic()
    written: list[str] = []
    markers_written: list[str] = []
    for op_index, op in enumerate(manifest.operations):
        _check_manifest_deadline(start, stage="op", op_index=op_index)
        match op:
            case InstallFileOp():
                data = (contents or {}).get(op_index)
                _execute_install_file_op(op, resolved=resolved, data=data)
                written.append(Path(op.dest_path).name)
            case WriteMarkerOp():
                _execute_write_marker_op(op, resolved=resolved)
                markers_written.append(Path(op.dest_path).name)
    post_action_results: list[dict] = []
    for action_index, action in enumerate(manifest.post_actions):
        _check_manifest_deadline(start, stage="post_action", op_index=action_index)
        post_action_results.append(_execute_post_action(action, resolved=resolved))
    return render_response(
        "ok",
        installed=written,
        markers_written=markers_written,
        post_actions=post_action_results,
    )


def _check_manifest_deadline(start: float, *, stage: str, op_index: int) -> None:
    if time.monotonic() - start > _MANIFEST_TIMEOUT:
        msg = (
            f"manifest exceeded {_MANIFEST_TIMEOUT}s cap at stage={stage} "
            f"op_index={op_index}"
        )
        raise _ManifestTimedOut(msg)


_MARKER_SUFFIX = ".fraisier-managed"


def _execute_post_action(action: PostAction, *, resolved: ResolvedAllowlist) -> dict:
    """Run a systemctl-based post-action; return a structured per-op result.

    The helper does NOT raise on systemctl non-zero — that's a deployment
    issue surfaced in the response, not a manifest-validation issue. The
    calling client decides whether to retry or surface.

    Security gate: ``disable_now`` and ``stop`` are only allowed against units
    that have a fraisier-managed marker present in one of the snapshotted
    dest_prefixes. Without this check a deploy_user could craft a manifest
    with ``disable_now sshd.service`` and have the root-running helper take
    down the host. The marker-presence check ties the action's scope to
    units fraisier itself installed.
    """
    if isinstance(action, (DisableNowAction, StopAction)) and not _marker_present(
        action.unit, resolved
    ):
        return {
            "kind": "disable" if isinstance(action, DisableNowAction) else "stop",
            "unit": action.unit,
            "ok": False,
            "rejected": (
                "no fraisier marker for this unit — refusing to disable/stop "
                "a unit fraisier did not install"
            ),
        }
    cmd, timeout = _post_action_cmd(action)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return {
            "kind": cmd[1] if len(cmd) > 1 else "unknown",
            "ok": False,
            "timeout": True,
        }
    return {
        "kind": cmd[1] if len(cmd) > 1 else "unknown",
        "ok": result.returncode == 0,
        "returncode": result.returncode,
        "stderr": result.stderr,
    }


def _marker_present(unit_name: str, resolved: ResolvedAllowlist) -> bool:
    """Check if ``<unit_name>.fraisier-managed`` exists in any snapshot dest_prefix.

    Path-existence check is intentionally not TOCTOU-hardened (no dir_fd).
    The window between this check and the subsequent systemctl call is
    benign: at worst we proceed to stop a unit that lost its marker
    microseconds ago, which is the operator-requested behaviour anyway.
    """
    for dest_prefix in resolved.dest_prefixes:
        marker = dest_prefix / (unit_name + _MARKER_SUFFIX)
        if marker.exists():
            return True
    return False


def _post_action_cmd(action: PostAction) -> tuple[list[str], int]:
    match action:
        case DaemonReloadAction():
            return ([_SYSTEMCTL, "daemon-reload"], _DAEMON_RELOAD_TIMEOUT)
        case EnableNowAction(unit=unit):
            return ([_SYSTEMCTL, "enable", "--now", unit], _ENABLE_NOW_TIMEOUT)
        case DisableNowAction(unit=unit):
            return ([_SYSTEMCTL, "disable", "--now", unit], _DISABLE_NOW_TIMEOUT)
        case StopAction(unit=unit):
            return ([_SYSTEMCTL, "stop", unit], _STOP_TIMEOUT)
    msg = f"unsupported post-action: {action!r}"
    raise TypeError(msg)


def _execute_install_file_op(
    op: InstallFileOp,
    *,
    resolved: ResolvedAllowlist,
    data: bytes | None = None,
) -> None:
    """Copy source bytes to dest, chmod 0644, write marker if present.

    TOCTOU defense (cycle 4.5 + post-Phase-7 hardening):

    1. Re-resolve dest parent; reject if it no longer matches the snapshot
       path. This catches a symlink-flipped *parent path*.
    2. ``os.open(parent_realpath, O_RDONLY | O_DIRECTORY)`` then ``fstat``
       and compare ``(st_dev, st_ino)`` against the snapshot. This catches
       a same-path *different directory* swap (someone unlinked the dest
       prefix and re-created it with a different inode).
    3. ``os.open(basename, O_CREAT | O_TRUNC | O_NOFOLLOW, dir_fd=parent_fd)``
       writes via the directory fd we just verified. ``O_NOFOLLOW`` means
       if an attacker has pre-planted a symlink at ``<dest_prefix>/<basename>``
       — e.g., pointing at ``/etc/passwd`` — the open fails with ELOOP and
       we abort rather than overwrite their target.
    4. Re-validate source against the snapshot's source_prefixes; open with
       ``O_NOFOLLOW`` so a swap from regular-file-to-symlink between
       resolve and read is caught.
    5. ``os.fchmod`` on the open fd (not the path) so the chmod can't race
       with a swap.

    Marker (when present) is written via the same parent_fd with the same
    ``O_NOFOLLOW`` discipline.
    """
    dest = Path(op.dest_path)
    parent_realpath = dest.parent.resolve(strict=True)
    parent_fd = _open_and_verify_dest_parent(parent_realpath, resolved)
    try:
        basename = dest.name
        if data is None:
            data = _read_source(op.source_path, resolved)
        _write_into_dir_fd(parent_fd, basename, data)
        if op.marker is not None:
            _write_marker_into_dir_fd(parent_fd, basename, op.marker)
    finally:
        os.close(parent_fd)


def _execute_write_marker_op(op: WriteMarkerOp, *, resolved: ResolvedAllowlist) -> None:
    """Write only the sidecar — used by 04's auto-backfill migration path.

    Same parent_fd + O_NOFOLLOW discipline as ``_execute_install_file_op``;
    no source bytes touched, no unit file written.
    """
    dest = Path(op.dest_path)
    parent_realpath = dest.parent.resolve(strict=True)
    parent_fd = _open_and_verify_dest_parent(parent_realpath, resolved)
    try:
        _write_marker_into_dir_fd(parent_fd, dest.name, op.marker)
    finally:
        os.close(parent_fd)


def _open_and_verify_dest_parent(
    parent_realpath: Path, resolved: ResolvedAllowlist
) -> int:
    """Open ``parent_realpath`` as a dir-fd and verify dev/inode vs snapshot."""
    matching_idx: int | None = None
    for i, p in enumerate(resolved.dest_prefixes):
        if p == parent_realpath:
            matching_idx = i
            break
    if matching_idx is None:
        msg = (
            f"TOCTOU detected: dest parent {parent_realpath} no longer "
            "matches a snapshot dest_prefix (parent symlink flipped?)"
        )
        raise ManifestRejected(msg)
    parent_fd = os.open(parent_realpath, os.O_RDONLY | os.O_DIRECTORY)
    try:
        st = os.fstat(parent_fd)
    except OSError:
        os.close(parent_fd)
        raise
    expected = resolved.dest_prefix_ids[matching_idx]
    if (st.st_dev, st.st_ino) != expected:
        os.close(parent_fd)
        msg = (
            f"TOCTOU detected: dest parent {parent_realpath} dev/inode "
            f"{(st.st_dev, st.st_ino)} differs from snapshot {expected} "
            "— directory was replaced between snapshot and execute"
        )
        raise ManifestRejected(msg)
    return parent_fd


#: A unit file is a few KiB; anything bigger is not one, and is not read whole.
_MAX_UNIT_BYTES = 1024 * 1024


def _read_source(source_path: str, resolved: ResolvedAllowlist) -> bytes:
    """Read source bytes once (O_NOFOLLOW), re-checked against the snapshot.

    Source path is re-validated against the snapshot's source_prefixes —
    defends against deploy_user swapping a source file between validate and
    read. The open uses O_NOFOLLOW so a symlink inserted after the resolve is
    caught.
    """
    source_realpath = Path(source_path).resolve(strict=True)
    if not any(source_realpath.is_relative_to(p) for p in resolved.source_prefixes):
        msg = (
            f"TOCTOU detected: source {source_realpath} is no longer "
            "under any snapshot source_prefix"
        )
        raise ManifestRejected(msg)

    try:
        src_fd = os.open(source_realpath, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            msg = (
                f"source {source_realpath} became a symlink after resolve "
                "— refusing to follow"
            )
            raise ManifestRejected(msg) from exc
        raise
    try:
        chunks: list[bytes] = []
        remaining = _MAX_UNIT_BYTES + 1
        while remaining > 0 and (chunk := os.read(src_fd, min(65536, remaining))):
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(src_fd)
    if remaining <= 0:
        msg = f"source {source_realpath} is larger than a unit file can be"
        raise ManifestRejected(msg)
    return b"".join(chunks)


def _write_into_dir_fd(parent_fd: int, basename: str, data: bytes) -> None:
    """Write *data* to ``parent_fd/basename``, mode 0644, never through a link."""
    dst_flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    try:
        dst_fd = os.open(basename, dst_flags, mode=_INSTALL_FILE_MODE, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            msg = (
                f"dest basename {basename!r} is a symlink — refusing "
                "to follow (O_NOFOLLOW)"
            )
            raise ManifestRejected(msg) from exc
        raise
    try:
        _write_all(dst_fd, data)
        os.fchmod(dst_fd, _INSTALL_FILE_MODE)
    finally:
        os.close(dst_fd)


def _write_marker_into_dir_fd(
    parent_fd: int, unit_basename: str, marker: MarkerMeta
) -> None:
    """Write the .fraisier-managed sidecar via ``parent_fd`` + O_NOFOLLOW."""
    marker_name = unit_basename + ".fraisier-managed"
    payload = {
        "version": 1,
        "fraises_yaml_path": marker.fraises_yaml_path,
        "fraise_name": marker.fraise_name,
        "environment": marker.environment,
        "job_name": marker.job_name,
    }
    data = (json.dumps(payload) + "\n").encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    try:
        fd = os.open(marker_name, flags, mode=_MARKER_FILE_MODE, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            msg = (
                f"marker {marker_name!r} is a symlink — refusing to follow (O_NOFOLLOW)"
            )
            raise ManifestRejected(msg) from exc
        raise
    try:
        _write_all(fd, data)
        os.fchmod(fd, _MARKER_FILE_MODE)
    finally:
        os.close(fd)


def _write_all(fd: int, data: bytes) -> None:
    """``os.write`` until every byte is written (writes can be short on EINTR)."""
    written = 0
    while written < len(data):
        written += os.write(fd, data[written:])


# ---------------------------------------------------------------------------
# Peer-creds wrapper + main entry point
# ---------------------------------------------------------------------------


def _serve_connection(
    conn: socket.socket,
    *,
    expected_uid: int | None,
    allowlist: Allowlist,
    resolved: ResolvedAllowlist | None = None,
    lock_path: Path | None = None,
) -> None:
    """SO_PEERCRED check then ``_handle_manifest``.

    Callers normally pass ``resolved`` so the snapshot is reused across many
    connections (``main`` resolves once at startup). Tests can omit it and a
    fresh snapshot is taken — they assert TOCTOU by snapshotting BEFORE the
    filesystem manipulation themselves.
    """
    if resolved is None:
        resolved = _resolve_allowlist(allowlist)
    if expected_uid is None:
        # A root helper with no deploy uid to check against serves nobody.
        logger.error("Refusing connection: no --deploy-user/--deploy-uid to check")
        conn.sendall(
            render_response(
                "rejected",
                reason="peer credentials cannot be checked: the helper unit names "
                "no --deploy-user that exists on this host",
            )
        )
        return
    try:
        check_peer_creds(conn, expected_uid=expected_uid)
    except PermissionError as exc:
        logger.warning("Rejecting connection: %s", exc)
        conn.sendall(
            render_response("rejected", reason=f"peer credentials rejected: {exc}")
        )
        return
    _handle_manifest(conn, allowlist=allowlist, resolved=resolved, lock_path=lock_path)


def main() -> None:  # pragma: no cover — exercised end-to-end by the smoke test
    """Entry point for ``fraisier-unit-installer``.

    Argv shape (set by the scaffold renderer)::

        fraisier-unit-installer --deploy-user <name> \\
            --allow <src_prefix>:<dest_prefix> [--allow ...]

    The socket file descriptor is provided by systemd via ``LISTEN_FDS``.
    """
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    deploy_uid, remaining = extract_deploy_uid(sys.argv[1:])
    project, env, remaining = _pop_project_env(remaining)
    allowlist = _parse_allowlist(remaining)
    resolved = _resolve_allowlist(allowlist)
    lock_path = _DEFAULT_LOCK_DIR / f"unit-installer-{project}-{env}.lock"
    global _policy_loader
    _policy_loader = lambda: load_policy(policy_path(project))  # noqa: E731
    server_sock = _build_server_socket()
    watch = VersionWatch()

    def _handle(conn: socket.socket) -> None:
        with conn:
            _serve_connection(
                conn,
                expected_uid=deploy_uid,
                allowlist=allowlist,
                resolved=resolved,
                lock_path=lock_path,
            )

    try:
        serve_until_stale(server_sock, _handle, is_stale=watch.is_stale)
    finally:
        server_sock.close()


def _pop_project_env(argv: list[str]) -> tuple[str, str, list[str]]:
    """Pull ``--project <name> --env <env>`` out of argv (renderer-injected)."""
    remaining = list(argv)

    def _pop(flag: str, default: str) -> str:
        if flag not in remaining:
            return default
        i = remaining.index(flag)
        if i + 1 >= len(remaining):
            return default
        value = remaining[i + 1]
        del remaining[i : i + 2]
        return value

    project = _pop("--project", "unknown")
    env = _pop("--env", "unknown")
    return project, env, remaining


def _parse_allowlist(argv: list[str]) -> Allowlist:
    """Parse ``--allow <src>:<dest>`` pairs from ``argv``."""
    entries: list[AllowlistEntry] = []
    i = 0
    while i < len(argv):
        if argv[i] == "--allow" and i + 1 < len(argv):
            spec = argv[i + 1]
            if ":" in spec:
                src, dst = spec.split(":", 1)
                entries.append(
                    AllowlistEntry(source_prefix=Path(src), dest_prefix=Path(dst))
                )
            i += 2
            continue
        i += 1
    return Allowlist(entries=tuple(entries))


def _build_server_socket() -> socket.socket:  # pragma: no cover
    import os

    listen_fds = int(os.environ.get("LISTEN_FDS", "0"))
    if listen_fds < 1:
        logger.error("LISTEN_FDS not set — run via systemd socket activation")
        sys.exit(1)
    server_sock = socket.fromfd(3, socket.AF_UNIX, socket.SOCK_STREAM)
    server_sock.setblocking(True)
    logger.info("fraisier-unit-installer ready")
    return server_sock


if __name__ == "__main__":
    main()
