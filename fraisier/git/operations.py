"""Bare repo + worktree git operations.

Uses the pattern: bare clone → fetch → checkout -f → reset --soft
to update a worktree without keeping a full .git directory in the
deployment path.
"""

import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path

from fraisier.errors import DeploymentError

logger = logging.getLogger("fraisier")

# Self-heal policy: a worktree that the porcelain checkout leaves stale is
# force-repopulated once. But a self-heal can mask a recurring environmental
# cause (a read-only filesystem, wrong permissions, a flapping mount) behind a
# green deploy — the exact silent-recovery masking that the version-stamp
# rollback work (#257) set out to remove. So the recovery is bounded: if the
# *same* worktree mismatches again within this many deploys of its last heal,
# the deploy fails hard and alerts instead of healing again.
_SELFHEAL_ESCALATE_WITHIN_DEPLOYS = 3
_SELFHEAL_STATE_FILE = "fraisier_selfheal_state.json"


def get_worktree_sha(worktree: Path, bare_repo: Path | None = None) -> str | None:
    """Read the SHA currently deployed into *worktree*.

    Pass *bare_repo* for the bare-repo + worktree layout fraisier deploys into.
    That worktree has **no ``.git`` directory**, so a plain
    ``git -C <worktree> rev-parse HEAD`` fails with "not a git repository" and
    silently reports None — on every deploy, not only the first. Since
    ``_previous_sha`` is assigned from this and nothing else, that made every
    rollback path a no-op (#321).

    Reading the bare repo's HEAD is correct rather than approximate:
    :func:`fetch_and_checkout` runs ``git --git-dir=<bare> reset --soft
    <new_sha>`` after each checkout, so the bare repo's HEAD *is* the deployed
    commit.

    Returns None when there is genuinely no deployed commit — an empty bare
    repo on a true first deploy — or when neither read succeeds.
    """
    attempts: list[list[str]] = []
    if bare_repo is not None:
        attempts.append(
            [
                "git",
                f"--git-dir={bare_repo}",
                f"--work-tree={worktree}",
                "rev-parse",
                "HEAD",
            ]
        )
    # Fall back to the in-worktree read so a plain-clone layout still works.
    attempts.append(["git", "-C", str(worktree), "rev-parse", "HEAD"])

    for cmd in attempts:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        except subprocess.CalledProcessError, OSError:
            continue
        sha = result.stdout.strip()
        if sha:
            return sha
    return None


#: Where each environment's last deployed commit is recorded, in the bare repo
#: the environments share. Its HEAD moves with every environment's deploy, so it
#: is not any one environment's "previous deploy"; these refs are. A ref also
#: keeps the commit reachable, so ``git gc`` cannot take a rollback target away.
DEPLOYED_REF_PREFIX = "refs/fraisier/deployed"


def deployed_ref(fraise: str, environment: str) -> str:
    """The ref recording what *environment* of *fraise* last deployed."""
    return f"{DEPLOYED_REF_PREFIX}/{fraise}/{environment}"


def read_deployed_sha(bare_repo: Path, fraise: str, environment: str) -> str | None:
    """The commit *environment* last deployed or rolled back to; None if unrecorded."""
    try:
        result = subprocess.run(
            [
                "git",
                f"--git-dir={bare_repo}",
                "rev-parse",
                "--verify",
                "--quiet",
                f"{deployed_ref(fraise, environment)}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError, subprocess.CalledProcessError:
        return None
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else None


def record_deployed_sha(
    bare_repo: Path, fraise: str, environment: str, revision: str
) -> None:
    """Record *revision* as what *environment* now runs.

    Raises ``subprocess.CalledProcessError`` when git cannot resolve or write
    it; the caller decides how loud that is.
    """
    sha = subprocess.run(
        [
            "git",
            f"--git-dir={bare_repo}",
            "rev-parse",
            "--verify",
            f"{revision}^{{commit}}",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        [
            "git",
            f"--git-dir={bare_repo}",
            "update-ref",
            deployed_ref(fraise, environment),
            sha,
        ],
        capture_output=True,
        text=True,
        check=True,
    )


def head_if_worktree_holds_it(bare_repo: Path, worktree: Path) -> str | None:
    """The bare repo's HEAD, only if *worktree*'s tracked files are that commit.

    For an environment deployed before its commit was recorded: the shared HEAD
    is its previous deploy only when its own tree says so. Another environment
    deployed since, or nothing deployed yet (a fresh clone's default branch),
    and this is None.

    Compared through a throwaway index read from HEAD, so neither the shared
    index (the last checkout of *any* environment) nor its stat cache decides.
    """
    sha = get_worktree_sha(worktree, bare_repo=bare_repo)
    if sha is None or not worktree.is_dir():
        return None
    with tempfile.TemporaryDirectory(prefix="fraisier-index-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        git = ["git", f"--git-dir={bare_repo}", f"--work-tree={worktree}"]
        try:
            subprocess.run(
                [*git, "read-tree", sha],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            result = subprocess.run(
                [*git, "diff", "--quiet", sha, "--"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError, subprocess.CalledProcessError:
            return None
    return sha if result.returncode == 0 else None


def get_commit_timestamp(git_dir: Path, sha: str) -> str | None:
    """Get the author date for a commit as ISO string (YYYY-MM-DD HH:MM:SS ±HHMM).

    Args:
        git_dir: Path to git directory (bare repo or .git)
        sha: Commit SHA to look up

    Returns:
        ISO timestamp string or None if commit not found or git fails
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(git_dir), "log", "-1", "--format=%ci", sha],
            capture_output=True,
            text=True,
            check=True,
        )
        ts = result.stdout.strip()
        return ts or None
    except subprocess.CalledProcessError:
        return None


#: Where ``fetch origin`` puts the remote's branches, so that ``origin/<branch>``
#: names them. ``git clone --bare`` sets no fetch refspec at all.
ORIGIN_FETCH_REFSPEC = "+refs/heads/*:refs/remotes/origin/*"


def clone_bare_repo(clone_url: str, bare_repo: Path) -> None:
    """Clone a bare repo if it doesn't already exist, ready to fetch branches.

    A bare clone copies the branches as its own ``refs/heads/*`` and configures
    no fetch refspec, so ``git fetch origin`` would update nothing and
    ``origin/<branch>`` would never exist. The standard refspec is added to a
    new clone, and to an existing one that has none (one cloned by an earlier
    fraisier); a refspec an operator configured is left alone.
    """
    if not bare_repo.exists():
        subprocess.run(
            ["git", "clone", "--bare", clone_url, str(bare_repo)],
            check=True,
            capture_output=True,
            text=True,
        )
    configured = subprocess.run(
        ["git", "-C", str(bare_repo), "config", "--get-all", "remote.origin.fetch"],
        capture_output=True,
        text=True,
        check=False,
    )
    if configured.returncode == 0 and configured.stdout.strip():
        return
    subprocess.run(
        [
            "git",
            "-C",
            str(bare_repo),
            "config",
            "--add",
            "remote.origin.fetch",
            ORIGIN_FETCH_REFSPEC,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def previous_deploy_sha(
    bare_repo: Path,
    worktree: Path,
    fraise: str | None = None,
    environment: str | None = None,
) -> str | None:
    """The commit a failed deploy of this environment may roll back to.

    Its own recorded deploy (:func:`record_deployed_sha`). The bare repo's HEAD
    is shared by every environment of the fraise and moves with each of their
    deploys, so it counts only for an environment deployed before its commit was
    recorded, and only while its worktree still holds that commit. None on a
    first deploy: the clone's default branch was never deployed here.
    """
    if fraise is not None and environment is not None:
        recorded = read_deployed_sha(bare_repo, fraise, environment)
        if recorded is not None:
            return recorded
    return head_if_worktree_holds_it(bare_repo, worktree)


def fetch_and_checkout(
    bare_repo: Path,
    worktree: Path,
    branch: str,
    *,
    fraise: str | None = None,
    environment: str | None = None,
) -> tuple[str | None, str]:
    """Fetch from origin and checkout into worktree.

    Returns (old_sha, new_sha). old_sha is what this environment ran before,
    the rollback target (see :func:`previous_deploy_sha`); None when there is
    none, as on a first deploy.
    """
    old_sha = previous_deploy_sha(bare_repo, worktree, fraise, environment)

    # Fetch latest from origin
    subprocess.run(
        ["git", "-C", str(bare_repo), "fetch", "origin"],
        check=True,
        capture_output=True,
        text=True,
    )

    # Resolve the new SHA
    result = subprocess.run(
        ["git", "-C", str(bare_repo), "rev-parse", f"origin/{branch}"],
        capture_output=True,
        text=True,
        check=True,
    )
    new_sha = result.stdout.strip()

    # Checkout into worktree
    subprocess.run(
        [
            "git",
            f"--work-tree={worktree}",
            f"--git-dir={bare_repo}",
            "checkout",
            "-f",
            new_sha,
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    # Critical: update worktree HEAD so git reports correct state.
    # Use --git-dir/--work-tree to support bare repo + worktree pattern
    # where the worktree has no .git directory.
    subprocess.run(
        [
            "git",
            f"--work-tree={worktree}",
            f"--git-dir={bare_repo}",
            "reset",
            "--soft",
            new_sha,
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    # Confirm the worktree files actually reflect new_sha before the caller
    # records it as the deployed version. A checkout that exits 0 without
    # populating the worktree would otherwise advance the recorded version
    # over stale code (the frozen-worktree failure mode).
    _verify_or_self_heal(bare_repo, worktree, new_sha)

    return old_sha, new_sha


def _verify_or_self_heal(bare_repo: Path, worktree: Path, new_sha: str) -> None:
    """Verify the worktree matches ``new_sha``; self-heal once, then escalate.

    On a mismatch the worktree is force-repopulated from the tree and
    re-verified — recovering a worktree the porcelain checkout left stale. The
    recovery is bounded (heal-once-then-escalate): if the *same* worktree
    mismatched again within ``_SELFHEAL_ESCALATE_WITHIN_DEPLOYS`` deploys of its
    last heal, the deploy fails hard and alerts instead of healing again, so a
    recurring environmental cause is not masked behind a green deploy (#257).

    Raises:
        DeploymentError: if the worktree still mismatches after a heal, or if a
            recurring mismatch trips the escalation window.
    """
    state = _read_selfheal_state(bare_repo)
    key = str(worktree)
    entry = state.setdefault(key, {"deploys": 0, "last_heal_deploy": None})
    entry["deploys"] += 1
    deploy_no = entry["deploys"]

    try:
        verify_worktree_at_sha(bare_repo, worktree, new_sha)
        _write_selfheal_state(bare_repo, state)
        return
    except DeploymentError as mismatch:
        last_heal = entry.get("last_heal_deploy")
        if _should_escalate(deploy_no, last_heal, _SELFHEAL_ESCALATE_WITHIN_DEPLOYS):
            since = deploy_no - last_heal  # type: ignore[operator]
            logger.critical(
                "Worktree %s mismatched again at deploy %d, only %d deploy(s) "
                "after a self-heal (deploy %d) — refusing to mask a recurring "
                "cause; failing the deploy.",
                worktree,
                deploy_no,
                since,
                last_heal,
            )
            _write_selfheal_state(bare_repo, state)
            raise DeploymentError(
                f"Worktree at {worktree} mismatched commit {new_sha[:8]} again "
                f"only {since} deploy(s) after a self-heal. A forced repopulate "
                "recovered it once but the mismatch recurred — this points to a "
                "persistent environmental cause (read-only filesystem, bad "
                "permissions, a flapping mount), not a one-off bad checkout. "
                "Failing hard rather than silently self-healing every deploy.",
                context={
                    "worktree": str(worktree),
                    "bare_repo": str(bare_repo),
                    "expected_sha": new_sha,
                    "deploy_number": deploy_no,
                    "last_heal_deploy": last_heal,
                    "escalate_within_deploys": _SELFHEAL_ESCALATE_WITHIN_DEPLOYS,
                },
                recovery_hint=(
                    "Investigate the worktree host: check filesystem mount "
                    "options (read-only?), ownership/permissions on "
                    f"{worktree}, and disk health. Recreate the worktree once "
                    "the underlying cause is fixed."
                ),
            ) from mismatch

        # Heal once: force a clean repopulate straight from the tree, then
        # re-verify. A still-stale worktree re-raises (the loud abort stands).
        logger.warning(
            "Worktree %s did not match %s after checkout; forcing repopulate "
            "(self-heal, deploy %d)",
            worktree,
            new_sha[:8],
            deploy_no,
        )
        force_repopulate_worktree(bare_repo, worktree, new_sha)
        verify_worktree_at_sha(bare_repo, worktree, new_sha)
        entry["last_heal_deploy"] = deploy_no
        _write_selfheal_state(bare_repo, state)
        logger.warning(
            "Worktree %s recovered to %s via forced repopulate at deploy %d",
            worktree,
            new_sha[:8],
            deploy_no,
        )


def _should_escalate(deploy_no: int, last_heal_deploy: int | None, within: int) -> bool:
    """Whether a mismatch should fail hard instead of self-healing again.

    ``True`` when this worktree was self-healed within the last ``within``
    deploys — a recurrence the bounded recovery must not keep papering over.
    """
    return last_heal_deploy is not None and (deploy_no - last_heal_deploy) <= within


def _selfheal_state_path(bare_repo: Path) -> Path:
    return bare_repo / _SELFHEAL_STATE_FILE


def _read_selfheal_state(bare_repo: Path) -> dict:
    """Read the per-worktree self-heal state, or ``{}`` if absent/unreadable."""
    try:
        data = json.loads(_selfheal_state_path(bare_repo).read_text())
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_selfheal_state(bare_repo: Path, state: dict) -> None:
    """Persist the self-heal state. Best-effort — a write failure only weakens
    the escalation bound, it must not fail an otherwise-healthy deploy."""
    try:
        _selfheal_state_path(bare_repo).write_text(json.dumps(state))
    except OSError as exc:
        logger.warning("Could not persist self-heal state in %s: %s", bare_repo, exc)


def force_repopulate_worktree(bare_repo: Path, worktree: Path, sha: str) -> None:
    """Forcibly rewrite the worktree's tracked files to match ``sha``.

    Stronger and more deterministic than ``git checkout``: ``read-tree --reset
    -u`` discards whatever index and working-tree state is present and writes
    the tree directly, then HEAD is moved explicitly with ``update-ref``. This
    recovers a worktree the normal checkout path left stale or partially
    updated.

    Like the rest of this module it only touches tracked files: untracked
    generated files (``version.json``), virtualenvs, and build output are left
    in place. It does not delete a worktree or remove untracked data.

    Args:
        bare_repo: Path to the bare repository.
        worktree: Path to the deployed worktree.
        sha: The commit to materialize into the worktree.
    """
    subprocess.run(
        [
            "git",
            f"--work-tree={worktree}",
            f"--git-dir={bare_repo}",
            "read-tree",
            "--reset",
            "-u",
            sha,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", f"--git-dir={bare_repo}", "update-ref", "--no-deref", "HEAD", sha],
        check=True,
        capture_output=True,
        text=True,
    )


def verify_worktree_at_sha(bare_repo: Path, worktree: Path, sha: str) -> None:
    """Verify the worktree's tracked files match ``sha`` exactly.

    After a checkout the working tree must reflect the target commit. If a
    checkout exits 0 without updating the worktree, the deploy would record a
    new version over stale code — the frozen-staging-worktree incident, where
    the worktree stayed pinned to an old commit while ``version.json`` advanced.

    The check diffs the working tree against ``sha`` using ``--git-dir`` /
    ``--work-tree`` so it works whether or not the worktree carries a ``.git``
    file, and only inspects tracked files (untracked build artifacts and
    virtualenvs are ignored).

    Args:
        bare_repo: Path to the bare repository.
        worktree: Path to the deployed worktree.
        sha: The commit the worktree is expected to match.

    Raises:
        DeploymentError: If the worktree does not match ``sha``.
    """
    result = subprocess.run(
        [
            "git",
            f"--work-tree={worktree}",
            f"--git-dir={bare_repo}",
            "diff",
            "--quiet",
            sha,
            "--",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return

    # Mismatch (or a diff error): collect the differing files for diagnostics.
    name_result = subprocess.run(
        [
            "git",
            f"--work-tree={worktree}",
            f"--git-dir={bare_repo}",
            "diff",
            "--name-only",
            sha,
            "--",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    stale_files = [line for line in name_result.stdout.splitlines() if line]

    raise DeploymentError(
        f"Worktree at {worktree} does not match deployed commit {sha[:8]} "
        f"after checkout ({len(stale_files)} file(s) differ). The working "
        "tree is frozen or only partially updated; refusing to record a new "
        "version over stale code.",
        context={
            "worktree": str(worktree),
            "bare_repo": str(bare_repo),
            "expected_sha": sha,
            "stale_files": stale_files[:20],
            "diff_returncode": result.returncode,
            "stderr": result.stderr.strip(),
        },
        recovery_hint=(
            "Inspect the worktree on the target host with "
            f"`git --git-dir={bare_repo} --work-tree={worktree} status`, then "
            "re-run the deploy. Recreate the worktree if its git state is "
            "corrupt."
        ),
    )
