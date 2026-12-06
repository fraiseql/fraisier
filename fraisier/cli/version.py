"""Version management commands (version show, version bump, ship)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import click

from fraisier._output import success

from ._helpers import console
from .main import main

if TYPE_CHECKING:
    from collections.abc import Callable

    from fraisier.config import ShipConfig
    from fraisier.ship.tags import TagPlan, VersionChange

logger = logging.getLogger(__name__)


def _get_systemd_version() -> str:
    """Get systemd version string, or 'Not detected' if unavailable."""
    try:
        import subprocess

        result = subprocess.run(
            ["systemctl", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode == 0:
            # First line is like "systemd 249 (249.7-1-arch)"
            return result.stdout.split("\n")[0]
    except subprocess.SubprocessError, FileNotFoundError, subprocess.TimeoutExpired:
        pass
    return "Not detected"


def _show_full_version(fraisier_version: str) -> None:
    """Display detailed version and system information."""
    import platform
    import sys

    console.print(f"[bold]Fraisier[/bold] v{fraisier_version}")
    console.print(
        f"[bold]Python[/bold]   {sys.version.split()[0]} ({platform.platform()})"
    )
    console.print(f"[bold]Systemd[/bold]  {_get_systemd_version()}")


@main.group(name="version", invoke_without_command=True)
@click.option("--full", is_flag=True, help="Show detailed system information")
@click.pass_context
def version_group(ctx: click.Context, full: bool) -> None:
    """Version management commands.

    \b
    Without subcommand: show Fraisier package version.
    With subcommand: manage project version.json.

    \b
    Examples:
        fraisier version            # Show package version
        fraisier version --full     # Show system details
        fraisier version show       # Show version.json info
        fraisier version bump patch # Bump patch version
    """
    if ctx.invoked_subcommand is None:
        from fraisier import __version__

        if full:
            _show_full_version(__version__)
        else:
            console.print(f"Fraisier v{__version__}")


@version_group.command(name="show")
@click.option(
    "--version-file",
    "-f",
    default="version.json",
    help="Path to version.json",
)
def version_show(version_file: str) -> None:
    """Show project version info from version.json.

    \b
    Examples:
        fraisier version show
        fraisier version show --version-file dist/version.json
    """
    from fraisier.versioning import read_version

    info = read_version(Path(version_file))
    if info is None:
        console.print(f"[red]Error:[/red] Version file not found: {version_file}")
        raise SystemExit(1)

    console.print(f"[bold]Version:[/bold]          {info.version}")
    if info.commit:
        console.print(f"[bold]Commit:[/bold]           {info.commit}")
    if info.branch:
        console.print(f"[bold]Branch:[/bold]           {info.branch}")
    if info.timestamp:
        console.print(f"[bold]Timestamp:[/bold]        {info.timestamp}")
    if info.environment:
        console.print(f"[bold]Environment:[/bold]      {info.environment}")
    if info.schema_hash:
        console.print(f"[bold]Schema Hash:[/bold]      {info.schema_hash}")
    if info.database_version:
        console.print(f"[bold]Database Version:[/bold] {info.database_version}")


@version_group.command(name="bump")
@click.argument("part", type=click.Choice(["major", "minor", "patch"]))
@click.option(
    "--pyproject",
    "-f",
    default="pyproject.toml",
    help="Path to pyproject.toml",
)
@click.option("--dry-run", is_flag=True, help="Show what would change")
@click.option(
    "--no-tag",
    is_flag=True,
    help="Do not print the `fraisier version tag` step for the new version",
)
def version_bump(
    part: str,
    pyproject: str,
    dry_run: bool,
    no_tag: bool,
) -> None:
    """Bump project version in pyproject.toml (major, minor, or patch).

    The bump is written to the file only: nothing is committed, so there is
    no commit to tag yet. Unless --no-tag is given, the command prints the
    `fraisier version tag` invocation that tags the version once it is
    committed and pushed.

    \b
    Examples:
        fraisier version bump patch
        fraisier version bump minor --dry-run
        fraisier version bump major --no-tag
    """
    from fraisier.versioning import bump_version, parse_semver, refresh_uv_lock

    path = Path(pyproject)
    old_version = _read_current_version(path)
    major, minor, patch_v = parse_semver(old_version)

    if part == "major":
        major += 1
        minor = 0
        patch_v = 0
    elif part == "minor":
        minor += 1
        patch_v = 0
    else:
        patch_v += 1

    new_version = f"{major}.{minor}.{patch_v}"

    if dry_run:
        console.print(f"[cyan]DRY RUN:[/cyan] {old_version} -> {new_version}")
        return

    result = bump_version(path, part)
    console.print(f"[green]Bumped:[/green] {old_version} -> {result.version}")
    lock_warning = refresh_uv_lock(path.parent)
    if lock_warning:
        console.print(f"[yellow]Warning:[/yellow] {lock_warning}")
    if not no_tag:
        from fraisier.ship.tags import repair_command, tag_name

        console.print(
            f"Not tagged yet: commit and push the bump, then run "
            f"`{repair_command(base=None, pyproject=pyproject, release=False)}` "
            f"to tag {tag_name(result.version)}."
        )


@version_group.command(name="tag")
@click.option(
    "--ref",
    default=None,
    help=(
        "Branch whose first-parent history holds the releases "
        "(default: origin/<ship.pr_base>, else origin/<current branch>)"
    ),
)
@click.option(
    "--pyproject",
    "-f",
    default="pyproject.toml",
    help="Path to pyproject.toml (its repository is the one tagged)",
)
@click.option("--push", is_flag=True, help="Push the new tags to origin")
@click.option(
    "--release",
    is_flag=True,
    help="Create a GitHub Release for each pushed tag (gh release create)",
)
@click.option(
    "--backfill",
    is_flag=True,
    help="Tag every version in the history that has no tag, not just the current one",
)
@click.option("--dry-run", is_flag=True, help="List the tags without creating them")
@click.option("--no-fetch", is_flag=True, help="Do not fetch the ref from origin first")
@click.pass_context
def version_tag(
    ctx: click.Context,
    ref: str | None,
    pyproject: str,
    push: bool,
    release: bool,
    backfill: bool,
    dry_run: bool,
    no_fetch: bool,
) -> None:
    """Tag the commit where each version landed as v<version>.

    A version lands at the first-parent commit of --ref where the version in
    pyproject.toml changes to it: the release commit of a direct push, or
    the squash/merge commit a release PR left on its base. Without
    --backfill, only the version at --ref is considered; with it, every
    version in the history is. A version that is already tagged (locally or
    on origin) is skipped, and no existing tag is ever moved. A version that
    appears twice is tagged at its first appearance, with a warning.

    Without --ref, only commits on origin/<ship.pr_base> or origin's
    default branch are tagged: a release commit that exists only on a
    feature branch is skipped with a warning. An explicit --ref (a branch or
    a commit SHA) tags what it names.

    \b
    Examples:
        fraisier version tag --dry-run
        fraisier version tag --push
        fraisier version tag --ref origin/dev --backfill --dry-run
        fraisier version tag --ref origin/dev --backfill --push
        fraisier version tag --push --release
    """
    from fraisier.ship import tags as t

    try:
        repo, relpath = t.locate_pyproject(Path(pyproject))
    except (t.TaggingError, ValueError) as exc:
        console.print(f"[red]Error:[/red] {pyproject}: {exc}")
        raise SystemExit(1) from None

    config = ctx.obj.get("config") if ctx.obj else None
    pr_base = config.ship.pr_base if config else None
    guarded = ref is None
    if ref is None:
        base = pr_base or _current_branch_in(repo)
        if base is None:
            console.print(
                "[red]Error:[/red] no --ref, no ship.pr_base and no current branch"
            )
            raise SystemExit(1)
        ref = f"origin/{base}"

    if not no_fetch and ref.startswith("origin/"):
        problem = t.fetch_branch(repo, ref.removeprefix("origin/"))
        if problem:
            console.print(
                f"[yellow]Warning:[/yellow] could not fetch {ref}: {problem}; "
                "using the local copy."
            )

    try:
        t.resolve_commit(repo, ref)
        changes = t.version_changes(repo, ref, relpath)
        existing = t.existing_tags(repo)
    except t.TaggingError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from None

    if backfill:
        plan = t.plan_backfill(changes, existing)
    else:
        current = t.version_at(repo, ref, relpath)
        if current is None:
            console.print(f"[red]Error:[/red] no version in {relpath} at {ref}")
            raise SystemExit(1)
        plan = t.plan_current(changes, current, existing)
        if plan.already_tagged:
            console.print(f"{t.tag_name(current)} (the version at {ref}) is tagged.")

    _print_duplicates(plan, changes)
    if guarded and plan.to_create:
        plan.to_create = _on_release_branches(
            repo, plan.to_create, pr_base, ref, pyproject=pyproject, release=release
        )
    subjects = t.commit_subjects(repo, [c.sha for c in plan.to_create])
    verb = "Would tag" if dry_run else "Tagging"
    for change in plan.to_create:
        console.print(
            f"{verb} {t.tag_name(change.version)} at {change.sha[:12]} "
            f"{subjects.get(change.sha, '')}"
        )
    if backfill:
        console.print(
            f"{len(plan.to_create)} tag(s) to create, "
            f"{len(plan.already_tagged)} version(s) already tagged, "
            f"{len(changes)} version change(s) on {ref}."
        )
    if dry_run:
        if push and plan.to_create:
            console.print(f"Would push {len(plan.to_create)} tag(s) to origin.")
        if release:
            console.print("Would create a GitHub Release for each pushed tag.")
        return

    failed = False
    created: list[str] = []
    for change in plan.to_create:
        try:
            t.create_tag(repo, change.version, change.sha)
            created.append(change.version)
        except t.TaggingError as exc:
            console.print(f"[yellow]Warning:[/yellow] {exc}")
            failed = True
    if created:
        success(f"Created {len(created)} tag(s)")

    pushed = False
    if push and created:
        try:
            t.push_tags(repo, created)
            pushed = True
            success(f"Pushed {len(created)} tag(s) to origin")
        except t.TaggingError as exc:
            console.print(f"[red]Push failed:[/red] {exc}")
            failed = True
    elif created:
        console.print("Tags are local; push them with --push.")

    if release:
        targets = list(created) if pushed else []
        if not backfill and plan.already_tagged:
            targets += plan.already_tagged
        if created and not pushed:
            console.print(
                "[yellow]Warning:[/yellow] --release needs the tags on GitHub; "
                "pass --push to release the new ones."
            )
        for version in targets:
            if not t.create_github_release(repo, version, console):
                failed = True

    if failed:
        raise SystemExit(1)


def _on_release_branches(
    repo: Path,
    candidates: list[VersionChange],
    pr_base: str | None,
    ref: str,
    *,
    pyproject: str,
    release: bool,
) -> list[VersionChange]:
    """Keep the commits on ``origin/<ship.pr_base>`` or origin's default branch.

    Applies when ``--ref`` was not given, so the history read is the
    current branch's: a release commit on a feature branch is skipped with a
    warning naming the command that tags it anyway (an explicit ``--ref``).
    """
    from fraisier.ship import tags as t

    branches = t.release_branches(repo, pr_base)
    if ref.removeprefix("origin/") in branches:
        return candidates
    kept = []
    for change in candidates:
        if t.release_branch_of(repo, change.sha, branches) is not None:
            kept.append(change)
            continue
        repair = t.repair_command(
            base=None, ref=change.sha, pyproject=pyproject, release=release
        )
        console.print(t.off_release_branch_note(change.sha, branches, repair))
    return kept


def _print_duplicates(plan: TagPlan, changes: list[VersionChange]) -> None:
    """Warn about every version that lands more than once."""
    first: dict[str, str] = {}
    for change in changes:
        first.setdefault(change.version, change.sha)
    for version, later in plan.duplicates.items():
        console.print(
            f"[yellow]Warning:[/yellow] v{version} lands {len(later) + 1} times; "
            f"using the first ({first[version][:12]}), ignoring "
            f"{', '.join(s[:12] for s in later)}"
        )


def _current_branch_in(repo: Path) -> str | None:
    """Return *repo*'s current branch, or None on detached HEAD."""
    import subprocess

    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    branch = result.stdout.strip() if result.returncode == 0 else ""
    return branch if branch and branch != "HEAD" else None


@main.command(name="ship")
@click.argument(
    "bump_type",
    type=click.Choice(["patch", "minor", "major"]),
    required=False,
    default=None,
)
@click.option("--no-bump", is_flag=True, help="Skip version bump")
@click.option("--dry-run", is_flag=True, help="Show what would happen")
@click.option("--no-deploy", is_flag=True, help="Skip deploy after push")
@click.option("--pr", "create_pr", is_flag=True, help="Create a PR after push")
@click.option("--pr-base", default=None, help="Base branch for the PR")
@click.option(
    "--pyproject",
    type=click.Path(),
    default="pyproject.toml",
    help="Path to pyproject.toml (single source of truth for version)",
)
@click.option(
    "--wait-deploy",
    is_flag=True,
    help="Wait for deployment to complete and verify via health check",
)
@click.option(
    "--deploy-timeout",
    type=int,
    default=300,
    help="Timeout in seconds for deployment verification",
)
@click.option(
    "--auto-merge",
    "auto_merge",
    is_flag=True,
    help=(
        "Enable GitHub auto-merge on the PR after push. "
        "Requires an existing PR; combine with --pr to create one."
    ),
)
@click.option(
    "--merge-method",
    type=click.Choice(["squash", "merge", "rebase"]),
    default=None,
    help=(
        "Merge method for auto-merge (squash/merge/rebase). "
        "Falls back to ship.merge_method in fraises.yaml."
    ),
)
@click.option(
    "--no-tag",
    is_flag=True,
    help="Do not tag the shipped version (overrides ship.tag in fraises.yaml)",
)
@click.option(
    "--merge-timeout",
    type=int,
    default=1800,
    help=(
        "With --pr --auto-merge --wait-deploy: seconds to wait for the PR to "
        "merge before tagging (default: 1800)"
    ),
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "json"]),
    default="text",
    help="Output format (default: text). JSON currently supported on --dry-run only.",
)
@click.pass_context
def ship(
    ctx: click.Context,
    bump_type: str | None,
    no_bump: bool,
    dry_run: bool,
    no_deploy: bool,
    create_pr: bool,
    pr_base: str | None,
    pyproject: str,
    wait_deploy: bool,
    deploy_timeout: int,
    auto_merge: bool,
    merge_method: str | None,
    no_tag: bool,
    merge_timeout: int,
    fmt: str,
) -> None:
    """Bump version, commit, push, tag, and deploy in one step.

    \b
    Examples:
        fraisier ship patch
        fraisier ship minor --dry-run
        fraisier ship patch --no-deploy
        fraisier ship patch --pr --pr-base dev
        fraisier ship --no-bump
        fraisier ship minor --auto-merge
        fraisier ship patch --pr --auto-merge --merge-method rebase

    \b
    Flag interactions:
        --pr               Create a PR after push. Requires --pr-base
                           (or ship.pr_base in fraises.yaml).
        --auto-merge       Enable GitHub auto-merge. Requires either
                           --pr (to create the PR first) or an existing
                           PR for HEAD.
        --wait-deploy      Block until the deploy reports success. With
                           --pr and --auto-merge, first wait (up to
                           --merge-timeout) for the PR to merge, then
                           tag the merge commit.
        --no-deploy        Skip the deploy step entirely; useful for
                           tag-only releases.
        --no-tag           Do not create the v<version> tag.

    \b
    Tagging (ship.tag, default true):
        Without --pr, v<version> is tagged on the release commit and
        pushed right after the branch. With --pr, the tag belongs on the
        commit the merge leaves on the base branch, so it is created only
        when ship waits for the merge (--auto-merge --wait-deploy);
        otherwise ship prints the `fraisier version tag` command to run
        after the merge. A tagging failure never fails the ship.
        --no-bump          Re-ship the current version without bumping.
                           Cannot combine with a bump-type argument.
    """
    if no_bump and bump_type is not None:
        console.print(
            "[red]Error:[/red] Cannot use --no-bump with a bump type argument"
        )
        raise SystemExit(1)
    if not no_bump and bump_type is None:
        console.print(
            "[red]Error:[/red] Bump type (patch, minor, major) is required "
            "unless --no-bump is set"
        )
        raise SystemExit(1)

    from fraisier.versioning import bump_version, refresh_uv_lock

    pyproject_path = Path(pyproject)
    current_version = _read_current_version(pyproject_path)

    # Resolve ship config (may be None if no fraises.yaml)
    config = ctx.obj.get("config") if ctx.obj else None
    ship_config: ShipConfig | None = config.ship if config else None

    # CLI flags take precedence; fall back to fraises.yaml ship: section defaults
    resolved_auto_merge = auto_merge or (
        ship_config.auto_merge if ship_config else False
    )
    resolved_merge_method = merge_method or (
        ship_config.merge_method if ship_config else "squash"
    )
    tagging = _ShipTagging(
        enabled=not no_tag and (ship_config.tag if ship_config else True),
        github_release=ship_config.github_release if ship_config else False,
        pyproject=pyproject,
        merge_timeout=merge_timeout,
        pr_base=ship_config.pr_base if ship_config else None,
    )

    if no_bump:
        if dry_run:
            _ship_dry_run_no_bump(
                current_version,
                pyproject_path,
                ship_config,
                create_pr,
                pr_base,
                no_deploy,
                auto_merge=resolved_auto_merge,
                merge_method=resolved_merge_method,
                bare_repo_skip=_resolve_bare_repo_skip() if not no_deploy else None,
                tagging=tagging,
            )
            return

        _ship_commit_push_deploy(
            current_version,
            ship_config,
            create_pr,
            pr_base,
            no_deploy,
            wait_deploy,
            deploy_timeout,
            auto_merge=resolved_auto_merge,
            merge_method=resolved_merge_method,
            label=f"v{current_version} (no bump)",
            expected_base_version=current_version,
            bump_kind=None,
            tagging=tagging,
        )
        return

    new = _calc_new_version(current_version, bump_type)

    if dry_run and fmt == "json":
        import json as _json

        click.echo(
            _json.dumps(
                {
                    "version": {
                        "old": current_version,
                        "new": new,
                        "bump_type": bump_type,
                    },
                    "dry_run": True,
                    "create_pr": create_pr,
                    "pr_base": pr_base,
                    "no_deploy": no_deploy,
                    "auto_merge": resolved_auto_merge,
                    "merge_method": resolved_merge_method,
                    "tag": tagging.enabled,
                },
                indent=2,
            )
        )
        return

    if dry_run:
        _ship_dry_run(
            current_version,
            new,
            bump_type,
            pyproject_path,
            ship_config,
            create_pr,
            pr_base,
            no_deploy,
            auto_merge=resolved_auto_merge,
            merge_method=resolved_merge_method,
            bare_repo_skip=_resolve_bare_repo_skip() if not no_deploy else None,
            tagging=tagging,
        )
        return

    assert bump_type is not None  # guaranteed by the CLI argument validation above

    # #253: defer the on-disk bump until after the check phases pass. The next
    # version is fully determined now (``new``), but writing it before the
    # checks means a failing check leaves a dirty, half-bumped tree the user
    # must hand-revert. The pipeline calls ``_apply_bump`` only once all checks
    # are green, so an aborted ship leaves the working tree exactly as it was.
    def _apply_bump() -> None:
        bump_version(pyproject_path, bump_type)
        success(f"Version bumped: {current_version} -> {new}")
        # Keep uv.lock's self-version in step so the release commit does not
        # ship a lockfile that every later bare `uv run` rewrites (#328). The
        # pipeline's `git add --update` stages the refreshed lockfile.
        lock_warning = refresh_uv_lock(pyproject_path.parent)
        if lock_warning:
            console.print(f"[yellow]Warning:[/yellow] {lock_warning}")

    _ship_commit_push_deploy(
        new,
        ship_config,
        create_pr,
        pr_base,
        no_deploy,
        wait_deploy,
        deploy_timeout,
        auto_merge=resolved_auto_merge,
        merge_method=resolved_merge_method,
        label=f"v{new}",
        expected_base_version=current_version,
        bump_kind=bump_type,
        apply_bump=_apply_bump,
        tagging=tagging,
    )


def _ship_commit_push_deploy(
    version: str,
    ship_config: ShipConfig | None,
    create_pr: bool,
    pr_base: str | None,
    no_deploy: bool,
    wait_deploy: bool,
    deploy_timeout: int,
    *,
    auto_merge: bool = False,
    merge_method: str = "squash",
    label: str,
    expected_base_version: str,
    bump_kind: str | None,
    apply_bump: Callable[[], None] | None = None,
    tagging: _ShipTagging | None = None,
) -> None:
    """Run the commit-push-PR-tag-deploy sequence."""
    # #232: race base is the PR target when --pr is set (origin/<pr_base> moves
    # while we run CI), else the current branch (operator pushes the current
    # branch and the webhook reads pyproject.toml from it).
    resolved_pr_base = pr_base or (ship_config.pr_base if ship_config else None)
    race_base = resolved_pr_base if create_pr else None

    _ship_with_pipeline(
        version,
        ship_config,
        expected_base_version,
        bump_kind,
        race_base,
        apply_bump,
        # #346: triggers need the resolved base whether or not a PR is being
        # created, so this is `resolved_pr_base` rather than `race_base`.
        trigger_base=resolved_pr_base,
    )

    pr_url: str | None = None
    if create_pr:
        pr_url = _ship_create_pr(version, pr_base, ship_config)
        if auto_merge and pr_url:
            _ship_enable_auto_merge(merge_method, pr_url=pr_url)
    elif auto_merge:
        _ship_enable_auto_merge(merge_method)

    success(f"Shipped {label}")

    if tagging is not None and tagging.enabled:
        _ship_tag(
            version,
            tagging,
            via_pr=create_pr or auto_merge,
            pr_url=pr_url,
            pr_created=pr_url is not None or not create_pr,
            wait_for_merge=auto_merge and wait_deploy,
            base=resolved_pr_base,
            bumped=bump_kind is not None,
        )

    if not no_deploy:
        _trigger_deploy_for_current_branch(
            wait_deploy, deploy_timeout, no_bump=bump_kind is None
        )


@dataclass(frozen=True)
class _ShipTagging:
    """How ``fraisier ship`` tags the version it ships."""

    enabled: bool
    github_release: bool
    pyproject: str
    merge_timeout: int
    #: ``ship.pr_base``: with origin's default branch, where a tag may go.
    pr_base: str | None = None


def _ship_tag(
    version: str,
    tagging: _ShipTagging,
    *,
    via_pr: bool,
    pr_url: str | None,
    pr_created: bool,
    wait_for_merge: bool,
    base: str | None,
    bumped: bool,
) -> None:
    """Tag ``v<version>`` on the commit that landed it; never fails the ship.

    Direct push: the release commit just pushed (for ``--no-bump``, the
    first-parent commit where the version first appeared). PR: the commit
    the merge left on the base branch, read from the host once the PR has
    merged — which needs ``--auto-merge --wait-deploy``; otherwise this only
    prints the command that tags it later.

    Either way the commit must be on ``origin/<ship.pr_base>`` or origin's
    default branch: a release pushed to a feature branch, or merged into
    some other branch, is not tagged (the warning names the command that
    tags it anyway).
    """
    from fraisier.ship import tags as t

    if not via_pr:
        base = _current_branch()
    repair = t.repair_command(
        base=base, pyproject=tagging.pyproject, release=tagging.github_release
    )
    name = t.tag_name(version)

    if via_pr and not (wait_for_merge and pr_created):
        console.print(
            f"Tag {name} goes on the commit the PR merge leaves on "
            f"{base or 'its base branch'}, so it is not created now. "
            f"After the merge, run:\n    {repair}"
        )
        return

    try:
        repo, relpath = t.locate_pyproject(Path(tagging.pyproject))
        if via_pr:
            from fraisier.ship.pr import wait_for_merge as wait

            state = wait(console, pr_url=pr_url, timeout=tagging.merge_timeout)
            if state is None or state.merge_commit is None:
                console.print(
                    f"[bold yellow]Warning: tag {name} was not created[/bold yellow]"
                    f" (the PR has not merged). After the merge, run:\n    {repair}"
                )
                return
            if base is None and state.base:
                base = state.base
                repair = t.repair_command(
                    base=base,
                    pyproject=tagging.pyproject,
                    release=tagging.github_release,
                )
            sha = state.merge_commit
            if base:
                problem = t.fetch_branch(repo, base)
                if problem:
                    raise t.TaggingError(f"could not fetch origin/{base}: {problem}")
                if not t.is_ancestor(repo, sha, f"origin/{base}"):
                    raise t.TaggingError(
                        f"merge commit {sha[:12]} is not on origin/{base}"
                    )
            if not bumped:
                landing_ref = f"origin/{base}" if base else sha
                sha = _landing_commit(repo, relpath, version, landing_ref)
        elif bumped:
            sha = t.resolve_commit(repo, "HEAD")
        else:
            sha = _landing_commit(repo, relpath, version, "HEAD")
        if sha is None:
            console.print(f"Tag {name} already exists, not moved")
            return
        branches = t.release_branches(repo, tagging.pr_base)
        if t.release_branch_of(repo, sha, branches) is None:
            console.print(
                t.off_release_branch_note(
                    sha,
                    branches,
                    t.repair_command(
                        base=None,
                        ref=sha,
                        pyproject=tagging.pyproject,
                        release=tagging.github_release,
                    ),
                )
            )
            return
        t.tag_release(
            repo,
            relpath,
            version,
            sha,
            console,
            github_release=tagging.github_release,
            repair=repair,
        )
    except Exception as exc:
        # Broad on purpose: tagging runs after the ship succeeded, and nothing
        # it raises may turn that success into a failure (the repair command
        # below finishes the job).
        console.print(
            f"[bold yellow]Warning: tag {name} was not created:[/bold yellow] {exc}\n"
            f"  The ship itself succeeded. Create the tag with:\n    {repair}"
        )


def _landing_commit(repo: Path, relpath: str, version: str, ref: str) -> str | None:
    """Return the first-parent commit of *ref* that landed *version*.

    None when ``v<version>`` is already tagged. Used by ``ship --no-bump``,
    whose own commit does not change the version.
    """
    from fraisier.ship import tags as t

    plan = t.plan_current(
        t.version_changes(repo, ref, relpath), version, t.existing_tags(repo)
    )
    if plan.already_tagged:
        return None
    if not plan.to_create:
        raise t.TaggingError(f"no commit on {ref} sets version {version}")
    return plan.to_create[0].sha


def _read_current_version(pyproject_path: Path) -> str:
    """Read and return the current version string from pyproject.toml."""
    from fraisier.versioning import read_pyproject_version

    try:
        return read_pyproject_version(pyproject_path)
    except FileNotFoundError:
        console.print(f"[red]Error:[/red] {pyproject_path} not found")
        raise SystemExit(1) from None
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from None


def _calc_new_version(current_version: str, bump_type: str | None) -> str:
    """Calculate the new version string."""
    from fraisier.versioning import parse_semver

    major, minor, patch_v = parse_semver(current_version)
    if bump_type == "major":
        return f"{major + 1}.0.0"
    if bump_type == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch_v + 1}"


def _ship_dry_run(
    current_version: str,
    new: str,
    bump_type: str | None,
    pyproject_path: Path,
    ship_config: ShipConfig | None,
    create_pr: bool,
    pr_base: str | None,
    no_deploy: bool,
    auto_merge: bool = False,
    merge_method: str = "squash",
    bare_repo_skip: Path | None = None,
    tagging: _ShipTagging | None = None,
) -> None:
    """Print dry-run plan for ship."""
    console.print(f"[cyan]DRY RUN:[/cyan] Would ship v{new}")
    console.print(f"  Bump: {current_version} -> {new} ({bump_type})")
    console.print(f"  File: {pyproject_path}")
    if ship_config and ship_config.checks:
        console.print("  Pipeline checks:")
        for c in ship_config.checks:
            console.print(f"    [{c.phase}] {c.name}: {' '.join(c.command)}")
    console.print("  Git: add, commit, push")
    if create_pr:
        base = pr_base or (ship_config.pr_base if ship_config else None)
        console.print(f"  PR: create against {base or '<default branch>'}")
    if auto_merge:
        console.print(f"  Auto-merge: enable ({merge_method})")
    _print_tag_note(tagging, create_pr or auto_merge)
    if not no_deploy:
        _print_deploy_note(bare_repo_skip)


def _ship_dry_run_no_bump(
    current_version: str,
    pyproject_path: Path,
    ship_config: ShipConfig | None,
    create_pr: bool,
    pr_base: str | None,
    no_deploy: bool,
    auto_merge: bool = False,
    merge_method: str = "squash",
    bare_repo_skip: Path | None = None,
    tagging: _ShipTagging | None = None,
) -> None:
    """Print dry-run plan for ship --no-bump."""
    console.print(f"[cyan]DRY RUN:[/cyan] Would ship v{current_version} (no bump)")
    console.print(f"  Version: {current_version} (unchanged)")
    console.print(f"  File: {pyproject_path}")
    if ship_config and ship_config.checks:
        console.print("  Pipeline checks:")
        for c in ship_config.checks:
            console.print(f"    [{c.phase}] {c.name}: {' '.join(c.command)}")
    console.print("  Git: add, commit, push")
    if create_pr:
        base = pr_base or (ship_config.pr_base if ship_config else None)
        console.print(f"  PR: create against {base or '<default branch>'}")
    if auto_merge:
        console.print(f"  Auto-merge: enable ({merge_method})")
    _print_tag_note(tagging, create_pr or auto_merge)
    if not no_deploy:
        _print_deploy_note(bare_repo_skip)


def _print_tag_note(tagging: _ShipTagging | None, via_pr: bool) -> None:
    if tagging is None:
        return
    if not tagging.enabled:
        console.print("  Tag: skip (--no-tag or ship.tag: false)")
    elif via_pr:
        console.print("  Tag: v<version> on the merge commit, once the PR merges")
    else:
        console.print("  Tag: v<version> on the release commit, pushed")


def _print_deploy_note(bare_repo_skip: Path | None) -> None:
    if bare_repo_skip:
        console.print(
            f"  Deploy: skip — bare repo {bare_repo_skip} not found"
            f" (webhook will deploy)"
        )
    else:
        console.print("  Deploy: trigger for branch-mapped fraises")


def _ship_create_pr(
    version: str,
    pr_base: str | None,
    ship_config: ShipConfig | None,
) -> str | None:
    """Create a PR after push. Returns the PR URL on success, None otherwise."""
    base = pr_base or (ship_config.pr_base if ship_config else None)
    if not base:
        console.print(
            "[red]Error:[/red] --pr-base required (or set ship.pr_base in fraises.yaml)"
        )
        raise SystemExit(1)
    from fraisier.ship.pr import create_pr as do_create_pr

    return do_create_pr(version, base, console)


def _ship_enable_auto_merge(merge_method: str, *, pr_url: str | None = None) -> None:
    """Enable auto-merge on the current PR."""
    from fraisier.ship.pr import enable_auto_merge

    enable_auto_merge(merge_method, console, pr_url=pr_url)


def _commit_release(version: str) -> None:
    """Create the `release: v{version}` commit, surviving spurious non-zero exits.

    git commit occasionally exits non-zero (e.g. transient gpg-agent
    stderr) *after* writing a valid commit object. We capture HEAD
    before the attempt; on non-zero exit, if HEAD now points at a fresh
    commit whose subject is `release: v{version}`, the commit landed and
    we proceed. Otherwise we surface git's stderr to err_console and
    re-raise. See issue #243.
    """
    import subprocess

    from ._helpers import err_console

    expected_subject = f"release: v{version}"

    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    head_before_hash = head_before.stdout.strip() if head_before.returncode == 0 else ""

    result = subprocess.run(
        ["git", "commit", "--no-verify", "-m", expected_subject],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return

    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    head_subject = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        capture_output=True,
        text=True,
        check=False,
    )
    head_after_hash = head_after.stdout.strip() if head_after.returncode == 0 else ""
    landed = (
        head_after.returncode == 0
        and head_subject.returncode == 0
        and head_after_hash not in ("", head_before_hash)
        and head_subject.stdout.strip() == expected_subject
    )
    if landed:
        stderr_blurb = (result.stderr or "").strip()
        console.print(
            f"[yellow]git commit exited {result.returncode} but the release "
            "commit is present on HEAD (hash advanced). Proceeding.[/yellow]"
        )
        if stderr_blurb:
            console.print(f"[yellow]git stderr was:[/yellow]\n{stderr_blurb}")
        return

    stderr_blurb = (result.stderr or "").strip()
    stdout_blurb = (result.stdout or "").strip()
    err_console.print("[red]git commit failed and HEAD did not advance.[/red]")
    if stderr_blurb:
        err_console.print(f"[red]stderr:[/red]\n{stderr_blurb}")
    if stdout_blurb:
        err_console.print(f"[red]stdout:[/red]\n{stdout_blurb}")
    raise subprocess.CalledProcessError(
        result.returncode,
        result.args,
        output=result.stdout,
        stderr=result.stderr,
    )


def _git_push() -> None:
    """Push to remote, setting upstream if needed (#45)."""
    import subprocess

    # Check if current branch has a remote tracking branch
    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        # No upstream configured — push with --set-upstream
        subprocess.run(["git", "push", "-u", "origin", "HEAD"], check=True)
    else:
        subprocess.run(["git", "push"], check=True)


def _ship_with_pipeline(
    version: str,
    ship_config: ShipConfig | None,
    expected_base_version: str,
    bump_kind: str | None,
    race_base: str | None,
    apply_bump: Callable[[], None] | None = None,
    trigger_base: str | None = None,
) -> None:
    """Ship using the check pipeline (--no-verify commit).

    A project without a `ship:` block in fraises.yaml (or no fraises.yaml
    at all) gets a synthetic empty config — the pipeline's check phases
    short-circuit when no checks are configured, but the
    migration-untracked check and commit/push still run.

    *apply_bump*, when given, writes the version bump to disk. It is invoked
    only after every check phase passes (issue #253), so a failed check leaves
    a clean working tree. ``None`` for ``ship --no-bump`` (nothing to write).

    *trigger_base* is the branch `triggers:` are evaluated against (#346). It
    is distinct from *race_base*, which is deliberately ``None`` unless ``--pr``
    was passed: a run without ``--pr`` has no version race to lose but still has
    triggered checks to select. Passing one for the other would evaluate
    triggers against nothing on every non-PR ship.
    """
    import subprocess

    from fraisier.config.schema import ShipConfig as _ShipConfig
    from fraisier.ship.pipeline import ShipPipeline

    config = ship_config or _ShipConfig()
    cwd = Path.cwd()
    pipeline = ShipPipeline(config, cwd, console, pr_base=trigger_base)

    # Pre-flight: detect untracked migration files that git add --update
    # would silently leave behind (see issue #181)
    migrations_dir = cwd / "db" / "migrations"
    migration_result = pipeline.check_untracked_migrations(migrations_dir)
    if not migration_result.success:
        raise SystemExit(1)

    # Auto-fixers, run against the working tree before any staging.
    console.print("[bold]Running fix checks...[/bold]")
    fix_result = pipeline.run_fix_phase()
    if not fix_result.success:
        console.print("[red]Fix checks failed, aborting ship.[/red]")
        raise SystemExit(1)

    # Validators and tests, also against the working tree.
    console.print("[bold]Running validation and tests...[/bold]")
    verify_result = pipeline.run_verify_phase()
    if not verify_result.success:
        console.print("[red]Validation/test checks failed, aborting ship.[/red]")
        raise SystemExit(1)

    # #253: every check is green — only now write the version bump. Deferring it
    # to here means a failed check above leaves the working tree exactly as the
    # user left it (no stray bump to revert, no double-bump on retry). The single
    # `git add --update` then stages the bump together with any fixer output.
    if apply_bump is not None:
        apply_bump()
    subprocess.run(["git", "add", "--update"], check=True)

    # #232: refuse to commit if origin advanced during local CI — the bump
    # we computed before CI would now produce a duplicate-version PR.
    _assert_no_version_race(
        target_version=version,
        expected_base_version=expected_base_version,
        bump_kind=bump_kind,
        pr_base=race_base,
    )

    # Commit with --no-verify (we already ran all checks)
    _commit_release(version)
    _git_push()


def _assert_no_version_race(
    *,
    target_version: str,
    expected_base_version: str,
    bump_kind: str | None,
    pr_base: str | None,
) -> None:
    """Fail loudly when origin's pyproject moved during local CI.

    Two concurrent ``fraisier ship`` invocations can both compute the same
    next version. The second to push produces a duplicate-version PR that
    auto-merge can't land. A short ``git fetch`` here closes the window:
    re-read origin's pyproject and compare against the version we observed
    at start. Mismatch ⇒ abort before commit so recovery is just a rebase.

    *pr_base* is the branch we compare against — the PR target when ``--pr``
    is set (the race is on ``origin/<pr_base>``, not the local feature
    branch), else the current branch.
    """
    import subprocess

    current_branch = _current_branch()
    if current_branch is None:
        # Detached HEAD or non-git tree — can't reason about origin/<branch>.
        return
    race_branch = pr_base or current_branch

    fetch = subprocess.run(
        ["git", "fetch", "--quiet", "origin", race_branch],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if fetch.returncode != 0:
        stderr = (fetch.stderr or "").strip()
        # "couldn't find remote ref" / "no such ref" → branch is missing on
        # origin (first push), there's nothing to race against. Anything
        # else (network, auth, …) is genuinely unknown — warn but proceed
        # so a flaky network can't block ship.
        if "couldn't find remote ref" in stderr or "no such ref" in stderr:
            return
        console.print(
            f"[yellow]Warning:[/yellow] could not fetch origin/{race_branch} "
            f"to verify version-race ({stderr or 'unknown'}); proceeding."
        )
        return

    origin_version = _read_pyproject_version_at_ref(f"origin/{race_branch}")
    if origin_version is None or origin_version == expected_base_version:
        return

    # Roll back the on-disk bump so the operator's working tree is clean
    # and `git pull --ff-only` / `git rebase` will not error on local
    # changes. Best-effort — if the restore fails we still abort.
    restore = subprocess.run(
        ["git", "checkout", "HEAD", "--", "pyproject.toml"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    restored_msg = (
        f"  Your local pyproject.toml has been restored to v{expected_base_version}.\n"
        if restore.returncode == 0
        else "  [yellow]Could not auto-restore pyproject.toml; run "
        "`git checkout HEAD -- pyproject.toml` manually.[/yellow]\n"
    )

    if bump_kind is None:
        # --no-bump re-ship can't recover automatically: origin already has
        # a newer version, so re-shipping at expected_base_version is also
        # a regression. The operator has to decide on a new version.
        next_action = (
            "    # origin/" + race_branch + " already has a newer version than "
            "your tree;\n"
            "    # decide whether to abandon, or re-bump and re-ship.\n"
            "    fraisier ship patch  # or minor/major\n"
        )
    else:
        next_action = f"    fraisier ship {bump_kind}\n"

    console.print(
        f"\n[red]✗ Version race detected.[/red]\n"
        f"  Started at v{expected_base_version}; would push v{target_version}.\n"
        f"  But origin/{race_branch} is now v{origin_version} — "
        f"another ship landed during local CI.\n\n"
        f"{restored_msg}"
        f"  Recover by rebasing onto fresh origin/{race_branch}:\n"
        f"    git checkout {race_branch} && git pull --ff-only\n"
        f"    git checkout {current_branch} && git rebase {race_branch}\n"
        f"{next_action}"
    )
    raise SystemExit(1)


def _current_branch() -> str | None:
    """Return the current branch name, or None on detached HEAD / no repo."""
    import subprocess

    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    branch = result.stdout.strip()
    if not branch or branch == "HEAD":
        return None
    return branch


def _read_pyproject_version_at_ref(ref: str) -> str | None:
    """Read the ``version`` field from pyproject.toml at *ref*, or None."""
    import re
    import subprocess

    result = subprocess.run(
        ["git", "show", f"{ref}:pyproject.toml"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        m = re.match(r'^version\s*=\s*"([^"]+)"', line)
        if m:
            return m.group(1)
    return None


def _resolve_bare_repo_skip() -> Path | None:
    """Return the bare_repo path if it is missing locally, else None.

    Used by dry-run to accurately preview whether a local deploy will be
    skipped in favour of the server-side webhook.  Failures are swallowed
    so dry-run always completes.
    """
    import subprocess as sp

    from fraisier.config import get_config
    from fraisier.deployers.mixins import GitDeployMixin

    from ._helpers import _get_deployer

    try:
        branch = sp.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        config = get_config()
        fraise_config = config.get_fraise_for_branch(branch)
        if not fraise_config:
            return None
        deployer = _get_deployer(fraise_config.get("type"), fraise_config)
        if isinstance(deployer, GitDeployMixin) and not deployer.bare_repo.exists():
            return deployer.bare_repo
    except Exception as exc:
        # Best-effort dry-run helper: any failure (not in a git repo, no
        # config, deployer build error, …) means "can't tell" — degrade
        # silently so dry-run still completes. Log at debug level so the
        # cause is recoverable from verbose logs without polluting normal
        # output. The broad catch is intentional; ``exc`` is bound for
        # observability.
        logger.debug("bare-repo skip probe failed: %s", exc, exc_info=True)
    return None


def _trigger_deploy_for_current_branch(
    wait_deploy: bool = False,
    deploy_timeout: int = 300,
    *,
    no_bump: bool = False,
) -> None:
    """Deploy all fraises mapped to the current git branch."""
    import subprocess as sp

    from fraisier.config import get_config
    from fraisier.locking import deployment_lock

    from ._helpers import _get_deployer

    try:
        branch = sp.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except sp.CalledProcessError:
        console.print("[yellow]Could not detect branch, skipping deploy[/yellow]")
        return

    try:
        config = get_config()
    except FileNotFoundError:
        console.print("[yellow]No fraises.yaml found, skipping deploy[/yellow]")
        return

    fraise_config = config.get_fraise_for_branch(branch)
    if not fraise_config:
        console.print(
            f"[yellow]No fraise mapped to branch '{branch}', skipping deploy[/yellow]"
        )
        return

    fraise_name = fraise_config["fraise_name"]
    environment = fraise_config["environment"]
    fraise_type = fraise_config.get("type")

    deployer = _get_deployer(fraise_type, fraise_config)
    if deployer is None:
        console.print(f"[red]Error:[/red] Unknown fraise type '{fraise_type}'")
        raise SystemExit(1)

    from fraisier.deployers.mixins import GitDeployMixin

    if isinstance(deployer, GitDeployMixin) and not deployer.bare_repo.exists():
        console.print(
            f"[yellow]Skipping local deploy for {fraise_name} ({environment}): "
            f"bare repo {deployer.bare_repo} not found — "
            f"deploy will be triggered via webhook.[/yellow]"
        )
        return

    console.print(f"[green]Deploying {fraise_name} -> {environment}...[/green]")
    try:
        with deployment_lock(fraise_name):
            result = deployer.execute()
    except PermissionError:
        # Lock dir not writable (developer machine) — skip local lock and deploy anyway.
        # The lock only guards against concurrent deploys on the server itself.
        console.print(
            "[yellow]Warning:[/yellow] Cannot acquire deploy lock "
            "(no write access to lock dir) — deploying without lock"
        )
        result = deployer.execute()
    except Exception as e:
        if "already running" in str(e).lower():
            console.print(f"[red]Deploy already running for '{fraise_name}'[/red]")
            raise SystemExit(1) from None
        raise

    if result.success:
        success(f"Deploy successful! {result.old_version} -> {result.new_version}")

        # Poll health endpoint if requested
        if wait_deploy:
            health_config = fraise_config.get("health_check")
            if health_config and "url" in health_config:
                health_url = health_config["url"]
                if no_bump:
                    # Operators running a bring-your-own release-please workflow
                    # can mistake the immediate-success health poll for the
                    # release-PR-triggered deploy they were expecting. Be
                    # explicit: this wait is for the current redeploy only.
                    console.print(
                        f"[cyan]--no-bump: no version change — polling "
                        f"v{result.new_version} to confirm the current "
                        f"redeploy stays healthy. A later release-PR merge "
                        f"(if any) produces a separate deploy.[/cyan]"
                    )
                console.print(f"[cyan]Verifying deployment at {health_url}...[/cyan]")

                from fraisier.ship.health_poll import poll_health_for_version

                poll_result = poll_health_for_version(
                    health_url=health_url,
                    expected_version=result.new_version,
                    timeout=deploy_timeout,
                    interval=10,
                    console_output=True,
                )

                if poll_result.success:
                    console.print(
                        f"[green]✓[/green] Deployment verified! "
                        f"Version {poll_result.final_version} is live "
                        f"({poll_result.elapsed_seconds:.1f}s)"
                    )
                else:
                    final_version = poll_result.final_version or "unknown"
                    console.print(
                        f"[red]✗[/red] Deployment verification failed. "
                        f"Expected {result.new_version}, got {final_version} "
                        f"(timeout after {poll_result.elapsed_seconds:.1f}s)"
                    )
                    raise SystemExit(1)
            else:
                console.print(
                    "[yellow]Warning:[/yellow] No health check URL configured, "
                    "skipping deployment verification"
                )

    else:
        console.print(f"[red]Deploy failed:[/red] {result.error_message}")
        raise SystemExit(1)
