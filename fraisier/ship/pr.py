"""PR operations for fraisier ship.

Provider-agnostic public API — delegates to a ``PRBackend`` resolved from the
configured git provider.  Adding support for a new provider means subclassing
``PRBackend`` and registering it in ``_BACKENDS``.
"""

from __future__ import annotations

import json
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from rich.console import Console


@dataclass(frozen=True)
class PRMergeState:
    """Where a PR stands: ``state`` is the host's word (OPEN, MERGED, CLOSED)."""

    state: str
    merge_commit: str | None = None
    base: str | None = None
    #: Auto-merge is enabled: an OPEN PR will merge by itself.
    auto_merge: bool = False

    @property
    def merged(self) -> bool:
        return self.state == "MERGED" and bool(self.merge_commit)


# ---------------------------------------------------------------------------
# Backend abstraction
# ---------------------------------------------------------------------------


class PRBackend(ABC):
    """Abstract PR operations for a specific git hosting provider."""

    @abstractmethod
    def create_pr(self, version: str, base: str, console: Console) -> str | None:
        """Create a PR and return its URL, or None on failure."""

    @abstractmethod
    def find_current_pr_url(self, console: Console) -> str | None:
        """Return the open PR URL for the current branch, or None."""

    @abstractmethod
    def enable_auto_merge(
        self, pr_url: str, merge_method: str, console: Console
    ) -> None:
        """Enable auto-merge on the given PR URL."""

    def merge_state(self, pr_url: str | None) -> PRMergeState | None:
        """Return the PR's state, or None when the host cannot say.

        *pr_url* None means the current branch's PR. Not abstract: a provider
        without support simply never reports a merge.
        """
        del pr_url
        return None


class GitHubPRBackend(PRBackend):
    """PR operations via the ``gh`` CLI (github.com and GitHub Enterprise)."""

    def create_pr(self, version: str, base: str, console: Console) -> str | None:
        result = subprocess.run(
            [
                "gh",
                "pr",
                "create",
                "--base",
                base,
                "--title",
                f"release: v{version}",
                "--body",
                f"Automated release of v{version} via `fraisier ship`.",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            url = result.stdout.strip()
            from fraisier._output import success

            success(f"PR created: {url}")
            return url
        console.print(f"[red]PR creation failed:[/red] {result.stderr.strip()}")
        return None

    def find_current_pr_url(self, console: Console) -> str | None:
        result = subprocess.run(
            ["gh", "pr", "view", "--json", "url", "-q", ".url"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            url = result.stdout.strip()
            if url:
                return url
        console.print(
            "[yellow]Auto-merge skipped:[/yellow] no open PR found for this branch. "
            "Create one first with [bold]--pr --pr-base <base>[/bold], "
            "or combine [bold]--auto-merge[/bold] with [bold]--pr[/bold]."
        )
        return None

    def enable_auto_merge(
        self, pr_url: str, merge_method: str, console: Console
    ) -> None:
        result = subprocess.run(
            ["gh", "pr", "merge", "--auto", f"--{merge_method}", pr_url],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            from fraisier._output import success

            success(f"Auto-merge enabled ({merge_method}): {pr_url}")
        else:
            console.print(
                f"[yellow]Auto-merge not enabled:[/yellow] {result.stderr.strip()}"
            )

    def merge_state(self, pr_url: str | None) -> PRMergeState | None:
        cmd = ["gh", "pr", "view"]
        if pr_url:
            cmd.append(pr_url)
        cmd += ["--json", "state,mergeCommit,baseRefName,autoMergeRequest"]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, check=False, timeout=60
            )
        except OSError, subprocess.SubprocessError:
            return None
        if result.returncode != 0:
            return None
        try:
            data = json.loads(result.stdout)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        commit = data.get("mergeCommit")
        sha = commit.get("oid") if isinstance(commit, dict) else None
        return PRMergeState(
            state=str(data.get("state", "")),
            merge_commit=sha or None,
            base=data.get("baseRefName") or None,
            auto_merge=bool(data.get("autoMergeRequest")),
        )


class UnimplementedPRBackend(PRBackend):
    """Fallback for providers that do not yet have CLI-based PR support."""

    def __init__(self, provider_name: str) -> None:
        self._provider = provider_name

    def _warn(self, console: Console, operation: str) -> None:
        console.print(
            f"[yellow]{operation} is not yet supported for provider "
            f"'{self._provider}'.[/yellow] "
            "Open a GitHub issue if you need this."
        )

    def create_pr(self, version: str, base: str, console: Console) -> str | None:
        self._warn(console, "PR creation")
        return None

    def find_current_pr_url(self, console: Console) -> str | None:
        return None

    def enable_auto_merge(
        self, pr_url: str, merge_method: str, console: Console
    ) -> None:
        self._warn(console, "Auto-merge")


# Map provider name → backend class.  Extend here to add new providers.
_BACKENDS: dict[str, type[PRBackend]] = {
    "github": GitHubPRBackend,
}


def get_pr_backend(provider_name: str) -> PRBackend:
    """Return the PR backend for *provider_name*, falling back to unsupported."""
    cls = _BACKENDS.get(provider_name)
    if cls is not None:
        return cls()
    return UnimplementedPRBackend(provider_name)


def _resolve_backend() -> PRBackend:
    """Resolve PR backend from the fraises.yaml git provider config."""
    try:
        from fraisier.config import get_config

        git_config = get_config().get_git_provider_config()
        provider_name = git_config.get("provider", "github")
    except FileNotFoundError:
        # No fraises.yaml found — default to GitHub.
        provider_name = "github"
    return get_pr_backend(provider_name)


# ---------------------------------------------------------------------------
# Public API — thin wrappers; version.py call sites are unchanged
# ---------------------------------------------------------------------------


def create_pr(
    version: str,
    base: str,
    console: Console,
    *,
    backend: PRBackend | None = None,
) -> str | None:
    """Create a PR for the shipped version.

    Args:
        version: Version being shipped (e.g. "1.2.3").
        base: Base branch for the PR.
        console: Rich console for output.
        backend: Override the provider backend (used in tests).

    Returns:
        PR URL on success, None on failure or unsupported provider.
    """
    return (backend or _resolve_backend()).create_pr(version, base, console)


def enable_auto_merge(
    merge_method: str,
    console: Console,
    *,
    pr_url: str | None = None,
    backend: PRBackend | None = None,
) -> None:
    """Enable auto-merge on a PR.

    When ``pr_url`` is provided (e.g. just created via ``--pr``), it is used
    directly.  When omitted, the backend asks the host whether an open PR
    already exists for the current branch, and emits an actionable hint if not.

    Args:
        merge_method: One of "squash", "merge", or "rebase".
        console: Rich console for output.
        pr_url: Known PR URL, or None to detect from the current branch.
        backend: Override the provider backend (used in tests).
    """
    resolved = backend or _resolve_backend()
    target = pr_url or resolved.find_current_pr_url(console)
    if target is None:
        return
    resolved.enable_auto_merge(target, merge_method, console)


def wait_for_merge(
    console: Console,
    *,
    pr_url: str | None = None,
    timeout: float,
    interval: float = 15.0,
    backend: PRBackend | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> PRMergeState | None:
    """Poll until the PR is merged; return its state, or None if it never is.

    None covers a PR that was closed unmerged, an open PR without auto-merge
    (it would never merge by itself, so there is no point waiting), one still
    open after *timeout* seconds, and a host that cannot report merges. The
    reason is printed.

    Args:
        console: Rich console for output.
        pr_url: The PR, or None for the current branch's PR.
        timeout: Seconds to wait in all.
        interval: Seconds between two polls.
        backend: Override the provider backend (used in tests).
        sleep: Override ``time.sleep`` (used in tests).
        clock: Override ``time.monotonic`` (used in tests).
    """
    resolved = backend or _resolve_backend()
    deadline = clock() + timeout
    console.print(
        f"Waiting for {pr_url or 'the PR'} to merge (up to {timeout:.0f}s)..."
    )
    while True:
        state = resolved.merge_state(pr_url)
        if state is None:
            console.print("[yellow]Could not read the PR's merge state.[/yellow]")
            return None
        if state.merged:
            return state
        if state.state == "CLOSED":
            console.print("[yellow]The PR was closed without merging.[/yellow]")
            return None
        if not state.auto_merge:
            # Nothing will merge it: waiting would only sit out the timeout.
            console.print(
                "[yellow]auto-merge is not enabled on the PR; "
                "not waiting for the merge.[/yellow]"
            )
            return None
        if clock() + interval > deadline:
            console.print(
                f"[yellow]The PR is still {state.state.lower() or 'open'} "
                f"after {timeout:.0f}s.[/yellow]"
            )
            return None
        sleep(interval)
