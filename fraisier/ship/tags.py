"""Release tags: ``v<version>`` on the commit that lands a version.

A version *lands* on a branch at the first-parent commit where the
``version`` in pyproject.toml changes to it: the release commit of a direct
push, or the squash/merge/rebase commit a PR leaves on its base. That commit is
what gets the annotated ``v<version>`` tag, never a feature-branch commit that a
squash merge leaves behind.

Everything here is idempotent: an existing tag is never moved or recreated,
whether it lives locally or only on ``origin``. ``fraisier ship`` tags through
:func:`tag_release`, which never raises; ``fraisier version tag`` plans with
:func:`plan_current` / :func:`plan_backfill` and repairs history.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from fraisier.versioning import pyproject_version_from_text

if TYPE_CHECKING:
    from collections.abc import Iterable

    from rich.console import Console


class TaggingError(RuntimeError):
    """A git or gh step of tagging failed."""


def tag_name(version: str) -> str:
    """Return the tag for *version*: ``v<version>``."""
    return f"v{version}"


def _git(
    repo: Path, *args: str, input_text: str | None = None, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        input=input_text,
        timeout=timeout,
    )


def _git_ok(repo: Path, *args: str, timeout: int = 60) -> str:
    result = _git(repo, *args, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise TaggingError(f"git {' '.join(args)} failed: {detail or 'no output'}")
    return result.stdout


def locate_pyproject(pyproject: Path) -> tuple[Path, str]:
    """Return ``(repository root, pyproject path relative to it)``.

    Raises:
        TaggingError: *pyproject* is not inside a git work tree.
    """
    directory = pyproject.resolve().parent
    top = _git_ok(directory, "rev-parse", "--show-toplevel").strip()
    if not top:
        raise TaggingError(f"{directory} is not in a git work tree")
    root = Path(top).resolve()
    try:
        relpath = pyproject.resolve().relative_to(root).as_posix()
    except ValueError:
        raise TaggingError(f"{pyproject} is not inside {root}") from None
    return root, relpath


def fetch_branch(repo: Path, branch: str, *, remote: str = "origin") -> str | None:
    """Fetch *branch* from *remote*; return git's complaint, or None on success."""
    result = _git(repo, "fetch", "--quiet", remote, branch, timeout=120)
    if result.returncode == 0:
        return None
    return (result.stderr or "").strip() or f"exit {result.returncode}"


def is_ancestor(repo: Path, sha: str, ref: str) -> bool:
    """Return True when *sha* is reachable from *ref*."""
    return _git(repo, "merge-base", "--is-ancestor", sha, ref).returncode == 0


def default_branch(repo: Path, *, remote: str = "origin") -> str | None:
    """Return *remote*'s default branch, or None when it cannot be told.

    The local ``refs/remotes/<remote>/HEAD`` first (no network), then
    ``git ls-remote --symref``.
    """
    local = _git(
        repo, "symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD"
    )
    if local.returncode == 0 and local.stdout.strip().startswith(f"{remote}/"):
        return local.stdout.strip().removeprefix(f"{remote}/")
    listing = _git(repo, "ls-remote", "--symref", remote, "HEAD", timeout=60)
    for line in listing.stdout.splitlines():
        head, _, name = line.partition("\t")
        if name == "HEAD" and head.startswith("ref: refs/heads/"):
            return head.removeprefix("ref: refs/heads/")
    return None


def release_branches(repo: Path, pr_base: str | None) -> list[str]:
    """The branches a release tag may sit on: ``ship.pr_base`` and the default."""
    branches = [pr_base, default_branch(repo)]
    return list(dict.fromkeys(b for b in branches if b))


def release_branch_of(repo: Path, sha: str, branches: list[str]) -> str | None:
    """Return the first of *branches* whose ``origin/`` copy contains *sha*.

    Each branch is fetched first (a failed fetch falls back to the local
    copy). None when *sha* is on none of them.
    """
    for branch in branches:
        fetch_branch(repo, branch)
        if is_ancestor(repo, sha, f"origin/{branch}"):
            return branch
    return None


def off_release_branch_note(sha: str, branches: list[str], repair: str) -> str:
    """The warning for a commit that is on no release branch."""
    where = " or ".join(f"origin/{b}" for b in branches) or "a release branch"
    return (
        f"[bold yellow]Warning:[/bold yellow] {sha[:12]} is not on {where}, "
        f"so it is not tagged. If it is a release, tag it with:\n    {repair}"
    )


def version_at(repo: Path, ref: str, relpath: str) -> str | None:
    """Return the pyproject version at *ref*, or None when unreadable."""
    result = _git(repo, "show", f"{ref}:{relpath}")
    if result.returncode != 0:
        return None
    return pyproject_version_from_text(result.stdout)


def resolve_commit(repo: Path, ref: str) -> str:
    """Return the full SHA *ref* names.

    Raises:
        TaggingError: *ref* does not name a commit.
    """
    return _git_ok(
        repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"
    ).strip()


@dataclass(frozen=True)
class VersionChange:
    """A first-parent commit at which pyproject's version changed."""

    sha: str
    version: str


def version_changes(repo: Path, ref: str, relpath: str) -> list[VersionChange]:
    """List, oldest first, the first-parent commits of *ref* that change the version.

    Reads pyproject.toml at every first-parent commit in two ``git cat-file``
    batches (one for blob ids, one for the distinct blobs), so a history of
    thousands of commits costs two processes, not thousands.
    """
    shas = _git_ok(repo, "rev-list", "--first-parent", "--reverse", ref).split()
    if not shas:
        return []
    check = _git(
        repo,
        "cat-file",
        "--batch-check=%(objectname) %(objecttype)",
        input_text="".join(f"{sha}:{relpath}\n" for sha in shas),
        timeout=300,
    )
    if check.returncode != 0:
        raise TaggingError(f"git cat-file failed: {check.stderr.strip()}")
    blob_of: list[str | None] = []
    for line in check.stdout.splitlines():
        parts = line.split()
        blob_of.append(parts[0] if len(parts) == 2 and parts[1] == "blob" else None)

    versions = _versions_of_blobs(repo, {b for b in blob_of if b})
    changes: list[VersionChange] = []
    previous: str | None = None
    for sha, blob in zip(shas, blob_of, strict=True):
        current = versions.get(blob) if blob else None
        if current is not None and current != previous:
            changes.append(VersionChange(sha=sha, version=current))
        previous = current
    return changes


def _versions_of_blobs(repo: Path, blobs: set[str]) -> dict[str, str | None]:
    if not blobs:
        return {}
    ordered = sorted(blobs)
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input="".join(f"{b}\n" for b in ordered).encode(),
        capture_output=True,
        check=False,
        timeout=300,
    )
    if proc.returncode != 0:
        raise TaggingError(f"git cat-file failed: {proc.stderr.decode().strip()}")
    out = proc.stdout
    versions: dict[str, str | None] = {}
    pos = 0
    for blob in ordered:
        header_end = out.index(b"\n", pos)
        size = int(out[pos:header_end].split()[2])
        body = out[header_end + 1 : header_end + 1 + size]
        pos = header_end + 1 + size + 1
        versions[blob] = pyproject_version_from_text(body.decode(errors="replace"))
    return versions


def existing_tags(repo: Path, *, remote: str | None = "origin") -> dict[str, str]:
    """Return ``{tag name: where}`` for every tag, locally and on *remote*.

    *where* is ``"local"`` or ``"origin"``. The remote listing is best-effort:
    a repository without that remote, or a network failure, falls back to the
    local tags (the push itself still refuses to overwrite a remote tag).
    """
    tags = dict.fromkeys(_git_ok(repo, "tag", "--list").split(), "local")
    if remote is None:
        return tags
    listing = _git(repo, "ls-remote", "--tags", "--refs", remote, timeout=60)
    if listing.returncode == 0:
        for line in listing.stdout.splitlines():
            ref = line.split("\t")[-1]
            name = ref.removeprefix("refs/tags/")
            tags.setdefault(name, remote)
    return tags


@dataclass
class TagPlan:
    """What ``fraisier version tag`` would do."""

    to_create: list[VersionChange] = field(default_factory=list)
    already_tagged: list[str] = field(default_factory=list)
    #: version -> SHAs of its later (untagged, ignored) occurrences
    duplicates: dict[str, list[str]] = field(default_factory=dict)


def _first_occurrences(
    changes: Iterable[VersionChange],
) -> tuple[dict[str, VersionChange], dict[str, list[str]]]:
    first: dict[str, VersionChange] = {}
    duplicates: dict[str, list[str]] = {}
    for change in changes:
        if change.version in first:
            duplicates.setdefault(change.version, []).append(change.sha)
        else:
            first[change.version] = change
    return first, duplicates


def plan_backfill(changes: list[VersionChange], tags: dict[str, str]) -> TagPlan:
    """Tag the first commit of every version that has no ``v<version>`` tag."""
    first, duplicates = _first_occurrences(changes)
    plan = TagPlan(duplicates=duplicates)
    for version, change in first.items():
        if tag_name(version) in tags:
            plan.already_tagged.append(version)
        else:
            plan.to_create.append(change)
    return plan


def plan_current(
    changes: list[VersionChange], version: str, tags: dict[str, str]
) -> TagPlan:
    """Tag the commit where *version* (the one at the ref) first landed."""
    first, duplicates = _first_occurrences(changes)
    plan = TagPlan(
        duplicates={version: duplicates[version]} if version in duplicates else {}
    )
    if tag_name(version) in tags:
        plan.already_tagged.append(version)
    elif version in first:
        plan.to_create.append(first[version])
    return plan


def create_tag(repo: Path, version: str, sha: str) -> None:
    """Create the annotated tag ``v<version>`` on *sha*; never moves one.

    Raises:
        TaggingError: git refused (e.g. the tag already exists).
    """
    name = tag_name(version)
    _git_ok(repo, "tag", "--annotate", "--message", f"release: {name}", name, sha)


def push_tags(repo: Path, versions: list[str], *, remote: str = "origin") -> None:
    """Push the given tags in one ``git push``, without force.

    Raises:
        TaggingError: the push failed (a tag the remote already has with a
            different target is refused, not overwritten).
    """
    if not versions:
        return
    refspecs = [f"refs/tags/{tag_name(v)}" for v in versions]
    _git_ok(repo, "push", remote, *refspecs, timeout=120)


def previous_tag(repo: Path, version: str) -> str | None:
    """Return the closest older ``v*`` tag reachable from ``v<version>``."""
    result = _git(
        repo,
        "describe",
        "--tags",
        "--abbrev=0",
        "--match",
        "v*",
        f"{tag_name(version)}^",
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def create_github_release(repo: Path, version: str, console: Console) -> bool:
    """Create the GitHub Release for ``v<version>`` unless it exists.

    Uses ``gh release create --verify-tag --generate-notes`` so a release is
    only ever made for a tag that is on GitHub already, with notes starting at
    the previous tag. Returns True when the release exists afterwards; a
    failure is printed as a warning, never raised.
    """
    name = tag_name(version)
    try:
        view = subprocess.run(
            ["gh", "release", "view", name, "--json", "tagName"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if view.returncode == 0:
            console.print(f"  release {name} already exists, skipped")
            return True
        cmd = ["gh", "release", "create", name, "--verify-tag", "--generate-notes"]
        cmd += ["--title", name]
        start = previous_tag(repo, version)
        if start:
            cmd += ["--notes-start-tag", start]
        result = subprocess.run(
            cmd, cwd=repo, capture_output=True, text=True, check=False, timeout=120
        )
    except (OSError, subprocess.SubprocessError) as exc:
        console.print(f"[yellow]Warning:[/yellow] GitHub release {name} failed: {exc}")
        return False
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        console.print(
            f"[yellow]Warning:[/yellow] GitHub release {name} not created: {detail}"
        )
        return False
    console.print(f"  release {name} created")
    return True


def repair_command(
    *, base: str | None, pyproject: str, release: bool, ref: str | None = None
) -> str:
    """The ``fraisier version tag`` command that finishes a skipped tagging.

    *ref* (e.g. a commit SHA) is passed as ``--ref`` as it is; otherwise
    *base* gives ``--ref origin/<base>``.
    """
    cmd = "fraisier version tag"
    if ref:
        cmd += f" --ref {ref}"
    elif base:
        cmd += f" --ref origin/{base}"
    if pyproject != "pyproject.toml":
        cmd += f" --pyproject {pyproject}"
    cmd += " --push"
    if release:
        cmd += " --release"
    return cmd


def tag_release(
    repo: Path,
    relpath: str,
    version: str,
    sha: str,
    console: Console,
    *,
    github_release: bool,
    repair: str,
) -> bool:
    """Tag *sha* as ``v<version>``, push the tag, optionally release it.

    Used by ``fraisier ship`` after the version has landed. Verifies that
    pyproject.toml at *sha* carries *version*, skips a tag that already exists
    (locally or on origin) and never raises: any failure prints a warning with
    *repair*, the command that finishes the job, and returns False.
    """
    name = tag_name(version)
    try:
        found = version_at(repo, sha, relpath)
        if found != version:
            raise TaggingError(
                f"pyproject.toml at {sha[:12]} has version {found or '<none>'}, "
                f"not {version}"
            )
        tags = existing_tags(repo)
        if name in tags:
            console.print(f"Tag {name} already exists ({tags[name]}), not moved")
            return True
        create_tag(repo, version, sha)
        try:
            push_tags(repo, [version])
        except TaggingError:
            # Leave nothing half-done: a local-only tag would make the repair
            # command believe the version is tagged.
            _git(repo, "tag", "--delete", name)
            raise
    except (TaggingError, OSError, subprocess.SubprocessError) as exc:
        console.print(
            f"[bold yellow]Warning: tag {name} was not created:[/bold yellow] {exc}\n"
            f"  The ship itself succeeded. Create the tag with:\n    {repair}"
        )
        return False
    console.print(f"[green]Tagged[/green] {name} at {sha[:12]} and pushed it")
    if github_release:
        create_github_release(repo, version, console)
    return True


def commit_subjects(repo: Path, shas: list[str]) -> dict[str, str]:
    """Return ``{sha: subject}`` for *shas*, in one ``git log`` call."""
    if not shas:
        return {}
    result = _git(repo, "log", "--no-walk=unsorted", "--format=%H %s", *shas)
    subjects: dict[str, str] = {}
    for line in result.stdout.splitlines():
        sha, _, subject = line.partition(" ")
        subjects[sha] = subject
    return subjects
