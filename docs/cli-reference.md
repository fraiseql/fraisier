# Fraisier CLI Reference

Complete reference for all `fraisier` commands.

```bash
fraisier [GLOBAL_OPTIONS] COMMAND [COMMAND_OPTIONS]
```

## Global Options

| Option | Description |
|--------|-------------|
| `-c`, `--config PATH` | Path to `fraises.yaml` configuration file |
| `--verbose`, `-v` | Enable debug logging |
| `--help` | Show help and exit |

---

## Core Commands

### fraisier init

Initialise a new `fraises.yaml` in the current directory from a template.

```bash
fraisier init [--output DIR] [--template TEMPLATE] [--force]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--output DIR` | Output directory (default: current directory) |
| `--template TEMPLATE` | Starter template: `generic`, `django`, `rails`, `node` (default: `generic`) |
| `--force` | Overwrite existing `fraises.yaml` |

**Examples:**

```bash
fraisier init
fraisier init --template django
fraisier init --output config/ --template node
```

The `django` and `rails` templates give `development` the `rebuild` strategy,
which drops and recreates the database through
`admin_url: postgresql:///postgres`: the local socket in libpq's default
directory, with peer authentication. The deploy OS user must exist as a
PostgreSQL role with `CREATEDB` (`createuser --createdb <deploy user>`); the
rebuild checks that before it drops anything.

---

### fraisier list

List all registered fraises and their environments.

```bash
fraisier list [--flat]
```

**Options:**

- `--flat` -- Show a flat table instead of the default tree view.

**Examples:**

```bash
# Tree view (default)
fraisier list

# Flat table view
fraisier list --flat
```

---

### fraisier deploy

**REMOVED** -- Deploy a fraise to an environment.

> **Note:** This command has been removed. Use `fraisier trigger-deploy` for all deployments.

```bash
fraisier deploy FRAISE ENVIRONMENT [OPTIONS]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise to deploy.
- `ENVIRONMENT` (required) -- Target environment.

**Options:**

| Option | Description |
|--------|-------------|
| `--dry-run` | Show what would happen without deploying |
| `--force` | Deploy even if current and latest versions match |
| `--if-changed` | Deploy only if the remote has new commits |
| `--skip-health` | Skip the post-deploy health check |
| `--no-rollback` | Disable automatic rollback on health check failure |
| `--job NAME` | Specify a job name (for scheduled fraises) |

**Automatic Configuration Synchronization**

When you run `fraisier deploy`, Fraisier automatically:
- Syncs `fraises.yaml` from the git worktree to the path in `FRAISIER_CONFIG` (set by the
  deploy service unit, defaults to `/opt/fraisier/fraises.yaml`)
- Detects if configuration changed using SHA-256 hash comparison
- Regenerates and installs scaffold files if needed

This keeps the server in sync with your git repository automatically. See [deployment-guide.md](./deployment-guide.md#first-deployment) for details.

**Examples:**

```bash
# Standard deploy
fraisier deploy my_api production

# Preview what would happen
fraisier deploy my_api production --dry-run

# Force redeploy even if versions match
fraisier deploy my_api production --force

# Deploy without health check
fraisier deploy my_api staging --skip-health

# Deploy a specific job within a scheduled fraise
fraisier deploy my_etl production --job nightly_sync

# Deploy only if there are new commits
fraisier deploy my_api production --if-changed

# Deploy without rolling back after a failed health check
fraisier deploy my_api production --no-rollback
```

---

### fraisier trigger-deploy

Trigger deployment by writing to systemd socket.

Connects to the deployment socket for the specified fraise and environment, sends a JSON deployment request, and waits for completion.

```bash
fraisier trigger-deploy FRAISE ENVIRONMENT [OPTIONS]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise to deploy.
- `ENVIRONMENT` (required) -- Target environment.

**Options:**

| Option | Description |
|--------|-------------|
| `--branch BRANCH` | Git branch to deploy (defaults to configured branch) |
| `--force` | Force deployment even if up to date |
| `--no-cache` | Skip deployment caches |
| `--timeout SEC` | Timeout in seconds (default: 300) |

**Examples:**

```bash
# Standard deployment
fraisier trigger-deploy my_api production

# Deploy specific branch
fraisier trigger-deploy my_api development --branch feature-x

# Force redeploy
fraisier trigger-deploy my_api staging --force

# Long-running deployment
fraisier trigger-deploy my_etl production --timeout 3600
```

---

### fraisier deployment-status

Show the last deployment status for a fraise.

Reads the deployment status from the socket-activated daemon's status file and displays current deployment information.

```bash
fraisier deployment-status FRAISE [OPTIONS]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.

**Options:**

| Option | Description |
|--------|-------------|
| `--json` | Output in JSON format |

**Examples:**

```bash
# Human-readable status
fraisier deployment-status my_api

# JSON output for scripting
fraisier deployment-status my_api --json
```

**Sample Output:**

```
Project: my_api
Environment: production
Status: success ✓
Deployed: abc1234 (2026-04-02T11:15:23Z)
Available: def5678
Health Check: healthy ✓
Duration: 2m 34s
```

---

### fraisier rollback

Roll back a fraise to its previous deployment.

```bash
fraisier rollback FRAISE ENVIRONMENT [OPTIONS]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.
- `ENVIRONMENT` (required) -- Target environment.

**Options:**

| Option | Description |
|--------|-------------|
| `--to-version SHA` | Roll back to a specific git commit SHA |
| `--force` | Skip confirmation prompt |

Rollback checks out the previous (or specified) commit, reverses database migrations by
the same number of steps that were applied in the failed deployment, and restarts the
service.

**Examples:**

```bash
# Roll back to the previous deployment
fraisier rollback my_api production

# Roll back to a specific SHA
fraisier rollback my_api production --to-version abc1234

# Roll back without confirmation
fraisier rollback my_api production --force
```

---

### fraisier status

Check the status of a fraise in an environment: current version, latest version, health, and recent deployments.

```bash
fraisier status FRAISE ENVIRONMENT
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.
- `ENVIRONMENT` (required) -- Target environment.

**Examples:**

```bash
fraisier status my_api production
fraisier status my_worker staging
```

---

### fraisier status-all

Show a table of all fraise states, with optional filters.

```bash
fraisier status-all [--environment ENV] [--type TYPE]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--environment ENV` | Filter by environment |
| `--type TYPE` | Filter by fraise type |

**Examples:**

```bash
# All fraises
fraisier status-all

# Only production
fraisier status-all --environment production

# Only API fraises
fraisier status-all --type api
```

---



**Options:**

| Option | Description |
|--------|-------------|
| `--status-file PATH` | Path to a custom `deployment_status.json` file |

**Examples:**

```bash
fraisier deploy-status
fraisier deploy-status --status-file /var/lib/fraisier/deployment_status.json
```

---

## Database Commands

### fraisier db reset

Reset a database from its template. This is a sub-second operation. Fraises with `external_db` are skipped.

```bash
fraisier db reset FRAISE -e ENV [--force]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.

**Options:**

| Option | Description |
|--------|-------------|
| `-e ENV` | Target environment (required) |
| `--force` | Skip confirmation prompt |

**Examples:**

```bash
fraisier db reset my_api -e development
fraisier db reset my_api -e development --force
```

---

### fraisier db migrate

Run database migrations using the configured framework (Django, Alembic, etc.).

```bash
fraisier db migrate FRAISE -e ENV [-d up|down]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.

**Options:**

| Option | Description |
|--------|-------------|
| `-e ENV` | Target environment (required) |
| `-d up\|down` | Migration direction (default: `up`) |

**Examples:**

```bash
fraisier db migrate my_api -e staging
fraisier db migrate my_api -e staging -d down
```

---

### fraisier db build

Build the database schema.

```bash
fraisier db build FRAISE -e ENV [--rebuild]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.

**Options:**

| Option | Description |
|--------|-------------|
| `-e ENV` | Target environment (required) |
| `--rebuild` | Drop and rebuild the database schema |

**Examples:**

```bash
fraisier db build my_api -e development
fraisier db build my_api -e development --rebuild
```

---

### fraisier db-check

Check database health and connection pool metrics.

```bash
fraisier db-check
```

---

### fraisier backup

Run a `pg_dump` backup of a fraise's database. Slim mode excludes tables configured for exclusion.

```bash
fraisier backup FRAISE -e ENV [--mode full|slim]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.

**Options:**

| Option | Description |
|--------|-------------|
| `-e ENV` | Target environment (required) |
| `--mode full\|slim` | Backup mode (default: `full`). `slim` excludes configured tables. |

**Examples:**

```bash
fraisier backup my_api -e production
fraisier backup my_api -e production --mode slim
```

The positional form above is shorthand for `fraisier backup run my_api -e production`.

With `tview_data: exclude` in the top-level `backup:` block, the dump leaves every
pg_tviews TVIEW's rows out. The file is then named `…_lean`, and the backup fails
if the archive still carries a TVIEW's rows or if fraisier cannot read pg_tviews.
A restore through fraisier refills the TVIEWs; a plain `pg_restore` does not. See
[Leaving TVIEW rows out of a dump](deployment-guide.md#leaving-tview-rows-out-of-a-dump-tview_data-471).

---

### fraisier backup prune

Apply the retention policy for a backup corpus this host *receives*, declared
under `backup.environments.<env>.retain`. See
[Retention for a corpus you receive](deployment-guide.md#retention-for-a-corpus-you-receive).

```bash
fraisier backup prune --env ENV [--name ENTRY] [--dry-run] [--json]
```

**Options:**

| Option | Description |
|--------|-------------|
| `-e, --env ENV` | Environment whose policy to apply (required) |
| `--name ENTRY` | Apply one entry rather than all of them |
| `--dry-run` | List what would be removed, remove nothing |
| `--json` | Machine-readable report on stdout |

Exits non-zero for an unknown `--name`, an environment with no policy, or a
`dir` that is not a directory — a retention policy that pruned nothing must
not report success.

Three conditions produce a WARNING on stderr and exit 0, so that neither a
broken producer nor a filling disk also stops the timer that is still working:

| condition | warning |
|---|---|
| the corpus survived only because of `keep_minimum` | the producer has stalled; names the newest dump's age |
| a dump contesting a floor slot is not a readable archive | names it; it does not hold a slot |
| the volume is below the entry's `min_free_gb` | names free space and the threshold |

The `--json` report carries an `invalid` list per entry. It is an **overlay**:
every path in it also appears in exactly one of `removed`, `kept` or
`exempted_by_minimum`, so summing all four double-counts the corpus. It lists
what verifying the floor examined, not a full audit of the directory — use
`fraisier doctor` for that.

**Examples:**

```bash
fraisier backup prune --env development
fraisier backup prune --env development --name production-full
fraisier backup prune --env development --dry-run
fraisier backup prune --env development --json | jq '.entries[].removed'
```

---

## Infrastructure Commands

### fraisier bootstrap

Provision a virgin server end-to-end via SSH. Connects as root (or `--ssh-user`) and
runs 10 ordered, idempotent steps to bring a fresh server to a state where
`fraisier validate-setup` passes and the first `fraisier trigger-deploy` can succeed.

Use this instead of manual server setup. Re-running on a partially-set-up server is safe —
steps that find the work already done are skipped.

```bash
fraisier bootstrap --environment <env> [OPTIONS]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--environment`, `-e` | Environment to bootstrap (required) |
| `--ssh-user` | Privileged SSH user for the initial connection (default: `root`) |
| `--ssh-key PATH` | Path to SSH private key |
| `--server HOST` | Override `environments.<env>.server` from `fraises.yaml` |
| `--dry-run` | Print all steps without executing anything |
| `--yes`, `-y` | Skip confirmation prompt |
| `--verbose`, `-v` | Show already-done steps and verbose install output |

**What it does (10 steps):**

1. Create the `deploy_user` system account
2. Add `deploy_user` to the `www-data` group
3. Install `uv` for `deploy_user`
4. Install `fraisier` for `deploy_user`
5. Create `/opt/<project>`, `/opt/fraisier`, `/run/fraisier`
6. Upload `fraises.yaml` to `/opt/fraisier/fraises.yaml`
7. Upload generated scaffold files to a temp directory
8. Run `install.sh --standalone` (systemd units, nginx, sudoers)
9. Enable and start the deploy socket unit
10. Run `fraisier validate-setup` remotely and report

The generated deploy service unit automatically sets `GIT_SSH_COMMAND=ssh -o
StrictHostKeyChecking=accept-new`, so the first `git fetch` succeeds without needing to
pre-populate `known_hosts` for github.com or your git host.

**Requirements:**

- `environments.<env>.server` must be set in `fraises.yaml`, or pass `--server <host>`
- SSH access as root (or another privileged user) to the target server

**Examples:**

```bash
# Bootstrap production (reads server from fraises.yaml)
fraisier bootstrap --environment production

# Preview all steps without executing
fraisier bootstrap --environment production --dry-run

# Override the target server
fraisier bootstrap --environment production --server 203.0.113.42

# Use a specific SSH key and non-root user
fraisier bootstrap -e production --ssh-user deployer --ssh-key ~/.ssh/id_ed25519

# Skip confirmation
fraisier bootstrap -e production --yes
```

**After bootstrap:**

```bash
# First deployment
fraisier trigger-deploy <fraise> production
```

---

### fraisier setup

Provision the server: create system users, directories, permissions, sudoers rules, and
install systemd units. Run once per server, or again after significant config changes.
Requires sudo / root.

This is the **manual, on-the-box** provisioning flow: it installs from
`scaffold.output_dir`, the CWD-relative tree you rendered with `fraisier scaffold` and
reviewed. For a fresh server, prefer [`fraisier bootstrap`](#fraisier-bootstrap), which
does the same provisioning end-to-end over SSH.

`setup` installs from `output_dir` but *also* copies that tree into
`scaffold.state_dir` (default `/var/lib/fraisier/<project>/scaffold`), which is where
deploys re-render the scaffold and where the root scaffold-install helper reads it. The
webhook env file is excluded from that copy. It carries `FRAISIER_WEBHOOK_SECRET` and
is installed only to `/etc/fraisier/<project>.webhook.env` at mode `0640`. See
[Two trees](deployment-guide.md#two-trees-output_dir-and-state_dir) for why the two
flows differ.

```bash
fraisier setup [OPTIONS]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--dry-run` | Show what would be provisioned without making changes |
| `--environment ENV` | Provision only this environment |
| `--server HOSTNAME` | Provision only environments assigned to this server |
| `--all-environments` | Provision every environment, including ones hosted elsewhere |
| `--yes`, `-y` | Skip confirmation prompt |

`--environment`, `--server` and `--all-environments` are mutually exclusive.

**Which environments get provisioned**

With no selector, `setup` works out which host this machine is and provisions
only that host's environments. It matches the machine's hostnames against
`servers:.machine_hostnames` first, then against logical server names.

- **No environment declares a `server:`** — single-host config. Every
  environment is provisioned, because "everything" and "this host's" are the
  same set.
- **The machine resolves to a declared host** — only that host's environments.
- **The machine resolves to nothing** — `setup` stops with an error naming this
  machine and the hosts the config knows (v0.57.0, #331). It does not fall back
  to provisioning everything: setup creates users, chowns trees and *enables*
  systemd units and nginx vhosts, so acting on every environment from a box
  that cannot identify itself is how a production host acquires development
  units. Register the machine under `servers:`, name the host with `--server`,
  or pass `--all-environments` to say "everything, deliberately".

**Examples:**

```bash
# Provision this host's environments (auto-detected)
sudo fraisier setup

# Provision only production
sudo fraisier setup --environment production

# Provision only environments on a named host
sudo fraisier setup --server prod.myserver.com

# Provision every environment regardless of host
sudo fraisier setup --all-environments

# Preview without changes
fraisier setup --dry-run
```

---

### fraisier scaffold

Generate infrastructure files from `fraises.yaml`. Outputs systemd units, nginx configuration, GitHub Actions workflows, sudoers rules, `install.sh`, and shell scripts.

```bash
fraisier scaffold [--dry-run]
```

**The artifact manifest** (v0.57.0)

Every render also writes `artifact-manifest.json` beside the files it
describes: for each artifact, where it came from, where it installs, under
which environment gate, and its sha256.

- **Every rendered file must have a disposition.** A file the classifier does
  not recognise is a hard error naming it — so a new artifact cannot be
  rendered and then installed by nobody, which is the "rendered ≠ installed"
  bug class (#323, #325). If you add one, give it a disposition in
  `fraisier/scaffold/artifacts.py`.
- `install.sh` is generated **from** the manifest and bakes in those hashes. It
  verifies the whole tree before installing anything and refuses a tree that
  does not match — an old installer against a fresh scaffold dir, or the
  reverse, would otherwise install files nobody described.
- `fraisier doctor` runs the same check, so a problem surfaces on your terminal
  or in CI rather than first on a live host mid-deploy.

`install.sh` also reports what it did *not* install: units owned by
`fraisier scheduled-install` (with their source tree), and artifacts that are
rendered but installed by nothing.

**Options:**

| Option | Description |
|--------|-------------|
| `--dry-run` | Show what files would be generated without writing them |
| `--server HOSTNAME` | Only generate files for environments assigned to this server |

**Examples:**

```bash
fraisier scaffold
fraisier scaffold --dry-run

# On a multi-server setup, generate only this server's files
fraisier scaffold --server prod.myserver.com
```

---

### fraisier scaffold-install

Install generated scaffold files to system locations (sudoers, systemd units, nginx configs, the systemctl wrapper script, system dependencies).

Must run `fraisier scaffold` first to generate the files. Requires sudo access or root privileges.

```bash
fraisier scaffold-install [OPTIONS]
```

**Prerequisites:**

- Must run `fraisier scaffold` first
- Must have sudo access (or be running as root)
- Generated files must be in `PROJECT_DIR` (usually `/opt/<project_name>`)

**Host scoping** (v0.59.0)

On a multi-host config, both the units *and* the managed directories are
scoped to this machine: a production-only host no longer creates the dev host's
`git_repo` and `app_path`. Paths that belong to no environment —
`/opt/fraisier`, `/var/lib/fraisier`, the config directory — are still created
everywhere.

Scoping is by `(fraise, environment)`
([#336](https://github.com/fraiseql/fraisier/issues/336)). Two fraises using
one environment name on different servers each install their own units only.
An environment declared in the global `environments:` section has no owning
fraise and binds every fraise using that name, so a config written that way
scopes exactly as it did before.

A few artifacts are scoped by environment alone, because no single fraise owns
them: the unit-installer helper is one per `(project, environment)`, and the
postgresql logging conf is per environment. Every host declaring that
environment installs them.

Units installed on a host before v0.59.0 that belong to a fraise running
elsewhere are **not** removed by re-running this command — they may be another
application's running services. `fraisier scaffold-diff` and `fraisier doctor`
list them with their owner; `--prune-foreign` disables and deletes them.

**Options:**

| Option | Description |
|--------|-------------|
| `--dry-run` | Preview what would be installed without making changes |
| `--validate-only` | Check prerequisites only (no installation) |
| `--yes`, `-y` | Skip confirmation prompt (useful for automation) |
| `--verbose`, `-v` | Enable verbose output |
| `--prune-foreign` | Disable and delete units owned by a fraise that does not run on this host. Never happens by default; run `scaffold-diff` first to see what would go. |
| `--only <category>` | Install one category: `nginx`, `systemd` or `sudoers` (repeatable). `scripts` and `ci` are accepted and install nothing: those files are used in place from the scaffold tree. |
| `--path <file>` | Install one file, relative to the rendered tree, e.g. `nginx/api.example.com.conf` or `systemd/api.service`. |

**Part of the scaffold** ([#501](https://github.com/fraiseql/fraisier/issues/501))

`--only` and `--path` narrow the whole command: the diff shown before the
prompt lists the selected files only, and the rendered `install.sh` runs with
the same filter. The category's check still runs: `nginx -t` before nginx is
reloaded (a refusal reloads nothing and fails the install), `visudo -c` before
the sudoers file is installed. Host setup (users, directories, packages) runs
only with a full install or a `systemd` one.

The root policy changes only for what was installed: the selected entries come
from this render, every other entry keeps what an operator last approved. That
needs a policy already in place, so the first install on a host is a full one.

A deploy still refuses while any root-owned file differs from its render. Its
error names the pending categories and the command that clears them, such as
`sudo fraisier scaffold-install --only nginx`.

`fraisier scaffold-diff` takes the same two options to narrow what it shows.
`sudo fraisier scaffold-diff --apply --only <category>` (or `--path`) installs
through this command, as root, with the same checks and policy update.

**Restarts under a live deploy** (v0.63.0)

A deploy runs `install.sh` whenever `fraises.yaml` changed, and it runs it from
*inside* the unit hosting that deploy — the webhook, or a deploy socket's
`deploy-daemon` instance. Restarting either from there SIGKILLs the deploy that
asked for the install, which is why any `fraises.yaml` change used to fail its
own deploy ([#349](https://github.com/fraiseql/fraisier/issues/349)).

`install.sh` now defers those restarts while a deploy is in flight, prints what
it deferred, and records it in `<deployment.lock_dir>/.deferred-restarts`. The
deploy pays that back when it finishes: a detached worker waits for the
deployment locks to drain, then restarts over the systemctl-helper socket. An
entry is cleared only when its restart succeeded, and `fraisier doctor`'s
`deferred_restarts` check reports whatever is left — see
[restarts a deploy defers](doctor.md#restarts-a-deploy-defers).

Units are also only reinstalled and restarted when their bytes actually changed,
so most `fraises.yaml` edits now restart nothing at all.

Running this command by hand restarts units as before, unless a deploy holds
its lock at that moment. install.sh then defers the restart of the unit hosting
that deploy in the same way. A held lock is the only signal it reads. On a
`lock_backend: database` host there is no lock file to probe, so a run there
always restarts.

**Examples:**

```bash
# Preview what would be installed
fraisier scaffold-install --dry-run

# Check prerequisites
fraisier scaffold-install --validate-only

# Install without confirmation prompt
fraisier scaffold-install --yes

# Install with verbose output
fraisier scaffold-install --verbose

# Install one nginx vhost, nothing else
sudo fraisier scaffold-install --path nginx/api.example.com.conf
```

**Typical Workflow:**

```bash
# 1. Generate infrastructure files
fraisier scaffold

# 2. Review the changes
git diff scripts/generated/

# 3. Preview installation (without changes)
fraisier scaffold-install --dry-run

# 4. Install to system
fraisier scaffold-install --yes

# 5. Verify services are running
systemctl status <service-name>
```

**Adding a `type: scheduled` job:**

When declaring a *new* `type: scheduled` job (with `systemd_service` and `systemd_timer` under `jobs.*`) in `fraises.yaml`, the host must be reconciled in this order:

```bash
# 1. Re-render scaffold output with the updated systemctl-helper allowlist.
fraisier scaffold

# 2. Install the regenerated helper unit — this is what actually updates
#    the on-disk allowlist so the webhook-driven deployer can manage the
#    new timer/service via the helper socket.
fraisier scaffold-install --yes

# 3. Lay down the job's unit files into /etc/systemd/system/ and enable
#    the timer. Reads from <app_path>/scripts/systemd/<unit>.
sudo fraisier scheduled-install --env <env>
```

Skipping steps 1–2 leaves the on-disk `fraisier-<project>-systemctl-helper.service` carrying the *old* allowlist (rendered before the new job was declared). Webhook-driven redeploys of the new timer will then be rejected by the helper socket until those steps run. The change to `_collect_allowed_services` in v0.28.0 updates the *generator*; the rendered helper unit on each host is a separate artefact that only refreshes when `scaffold-install` runs.

Steps 1–2 also matter on **upgrade**, not just when adding a job. From v0.71.0 the deployer enables and starts the timer through the helper socket instead of `sudo systemctl` — `sudo` cannot run from the `NoNewPrivileges` deploy and webhook units at all ([#382](https://github.com/fraiseql/fraisier/issues/382)). The helper's *action* list lives in the fraisier version installed on the host, so after upgrading fraisier there, re-run `fraisier scaffold && sudo fraisier scaffold-install --yes` to restart the helper on the new code. Until that runs, a scheduled deploy fails at the timer with a message naming this remedy.

#### `--via-socket` (v0.29+)

By default `fraisier scheduled-install` writes directly into `/etc/systemd/system/` and runs `systemctl` itself — both of which require root, so the operator must invoke the whole command under `sudo`.

The `--via-socket` flag routes the apply through the new `fraisier-unit-installer` socket helper (also rendered by `scaffold` in v0.29). The helper runs as root under systemd; the CLI itself can run as the deploy user. Drops the `sudo` requirement and gains real SO_PEERCRED enforcement, a render-time allowlist, and TOCTOU realpath checks on the dest parent.

```bash
fraisier scheduled-install --env production --via-socket --yes
```

By default the CLI uses `/run/fraisier/<env>/unit-installer-<project>.sock`. Override with `--socket-path` if you've rendered the helper to a different path.

The helper must be on the host first: run `fraisier scaffold && fraisier scaffold-install --yes` once on each host after upgrading to v0.29. If the socket isn't present, `--via-socket` fails with an actionable error pointing at `scaffold-install`.

`--via-socket` will become the default in a future release; the legacy direct-write path will stay available behind an opt-out flag for at least one release after that.

#### `--prune` (v0.29+)

Removes orphan units — those still on disk under their `.fraisier-managed` marker but no longer declared in `fraises.yaml`. Operator-driven cleanup for fraises (or job entries within them) that have been removed from config.

```bash
# List what would be pruned for this env. No writes.
sudo fraisier scheduled-install --env production --prune --dry-run

# Actually disable + remove the orphans.
sudo fraisier scheduled-install --env production --prune --yes
```

`--prune` walks `/etc/systemd/system/` for `*.fraisier-managed` markers whose `environment` field matches `--env` and whose `fraises_yaml_path` resolves to the same file as the current config (per-yaml + per-env scoping — running `--prune --env staging` from one project won't sweep another project's production units that happen to share a host). For each match:

1. If the unit is `.timer`, `systemctl disable --now` it first (so it can't fire mid-prune).
2. Else (the `.service` half), `systemctl stop` it.
3. Remove the unit file and its `.fraisier-managed` sidecar.
4. After all removes, `systemctl daemon-reload` once.

Markers without a paired unit on disk (operator manually `rm`'d the `.timer` but left the sidecar) or with corrupt JSON are classified as `stale_marker` — the marker is cleaned up, no `systemctl` invocations.

**Markers are advisory, not authenticated.** They live in `/etc/systemd/system/`, which is root-only-write — an unprivileged adversary on the host cannot plant fake markers to bait `--prune` into removing a victim unit. A root-side adversary can do anything anyway; the marker convention is a cross-project / cross-env safety net for honest operator mistakes, not a defense against root.

v0.29 only supports `--prune` under operator-typed `sudo` (the CLI walks the filesystem and invokes `systemctl` directly). `--prune --via-socket` will land in v0.30 with `RemoveFileOp` + ordered pre-actions in the helper protocol.

#### Webhook-driven auto-install (v0.29+)

After running `fraisier scaffold-install` once per host, webhook deploys of `type: scheduled` fraises **automatically** install new unit files into `/etc/systemd/system/` via the unit-installer socket helper. The manual `sudo fraisier scheduled-install` workflow becomes an override (rollback debugging, change-control), not a routine post-deploy step.

The drift policy per env lives in fraises.yaml:

```yaml
fraises:
  alerter:
    type: scheduled
    environments:
      production:
        scheduled:
          auto_install:
            on_missing: install       # default — copy new units from worktree
            on_drift: fail             # default — refuse to overwrite hand-edits
            # on_drift: overwrite      # opt-in: repo is source of truth
            # on_drift: skip           # opt-in: leave hand-edits, log warning
```

`on_drift` choices:

- **`fail`** (default): webhook deploy aborts before any write when source and dest differ. The operator sees the drifted unit names in the deploy error. Resolve by reverting the hand-edit, running `fraisier scheduled-install --env <env> --validate-only` to confirm convergence, or opting into `overwrite` / `skip` per-fraise.
- **`overwrite`**: webhook silently replaces the drifted dest with source. A `WARNING` is logged listing each unit overwritten. The `deploy_event` carries `drift_overwrites: [...]` so external tooling can surface the change.
- **`skip`**: webhook leaves drifted dest alone, logs a `WARNING`, and records the units in `deploy_event.skipped_drift_units`. ABSENT units (new declarations) still install.

Hosts that haven't been bootstrapped with v0.29's helper (no `/run/fraisier/<env>/unit-installer-<project>.sock`) silently fall back to the legacy systemctl path with a `WARNING` log pointing at `scaffold-install`. Run `fraisier scaffold-install --yes` once per host to close the gap.

Concurrent-deploy contention: if another deploy is in flight when the webhook tries to install, the helper returns `busy` and the deployer retries with 1s / 3s / 10s backoffs. Past the budget (3 attempts, ≤30s total wait), the deploy fails with `another deploy in flight` so the operator knows it's a contention issue, not a code bug.

The webhook never runs `--prune`. Orphan removal stays an explicit operator opt-in.

---

### fraisier validate-deployment

Run a comprehensive readiness check for a specific fraise/environment before deploying.
Checks config validity, bare repo reachability, required env vars, the systemctl wrapper
script, systemd service registration, and database credentials.

```bash
fraisier validate-deployment FRAISE ENVIRONMENT [--json]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.
- `ENVIRONMENT` (required) -- Target environment.

**Options:**

| Option | Description |
|--------|-------------|
| `--json` | Output results as structured JSON |

**Examples:**

```bash
fraisier validate-deployment my_api production
fraisier validate-deployment my_api production --json
```

---

### fraisier validate

Run pre-deploy validation checks: `config_valid`, `deploy_user`, and `fraises_have_environments`.

```bash
fraisier validate [--json]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--json` | Output results as structured JSON |

**Examples:**

```bash
fraisier validate
fraisier validate --json
```

---

### fraisier health

Check health of all services. Displays a table by default.

```bash
fraisier health [--env ENV] [--json] [--wait]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--env ENV` | Filter by environment |
| `--json` | Output as JSON |
| `--wait` | Wait for services to become healthy |

**Examples:**

```bash
fraisier health
fraisier health --env production
fraisier health --json
fraisier health --env staging --wait
```

---

## Version Commands

### fraisier version

Show the Fraisier package version.

```bash
fraisier version
```

---

### fraisier version show

Show contents of `version.json`: version, commit, branch, schema hash, and database version.

```bash
fraisier version show [--version-file PATH]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--version-file PATH` | Path to a custom `version.json` file |

**Examples:**

```bash
fraisier version show
fraisier version show --version-file /opt/my_api/version.json
```

---

### fraisier version bump

Bump the semantic version in `pyproject.toml` (and `uv.lock`'s copy of it).

```bash
fraisier version bump major|minor|patch [--pyproject PATH] [--dry-run] [--no-tag]
```

**Arguments:**

- `major|minor|patch` (required) -- The version component to bump.

**Options:**

| Option | Description |
|--------|-------------|
| `--pyproject PATH`, `-f` | Path to `pyproject.toml` (default: `pyproject.toml`) |
| `--dry-run` | Show what the new version would be without writing |
| `--no-tag` | Do not print the `fraisier version tag` step |

`version bump` only writes the file: nothing is committed, so there is no
commit to tag yet. It prints the `fraisier version tag` command that tags the
version once the bump is committed and pushed; `--no-tag` leaves that line out.
`fraisier ship` commits, pushes and tags in one go.

**Examples:**

```bash
fraisier version bump patch
fraisier version bump minor --dry-run
fraisier version bump major --no-tag
```

---

### fraisier version tag

Tag the commit where a version landed as `v<version>` (annotated). Safe to
run any number of times: a version that already has a tag, locally or on
`origin`, is skipped, and no existing tag is ever moved.

```bash
fraisier version tag [--ref REF] [--pyproject PATH] [--push] [--release] [--backfill] [--dry-run] [--no-fetch]
```

A version *lands* at the commit, on the first-parent history of `--ref`, where
the `version` in `pyproject.toml` changes to it: the release commit of a
direct push, or the squash, merge or rebased commit a release PR leaves on its
base. Commits of a merged feature branch are never tagged.

| Option | Description |
|--------|-------------|
| `--ref REF` | History to read: a branch or a commit SHA (default: `origin/<ship.pr_base>`, else `origin/<current branch>`). A `origin/…` ref is fetched first. Without `--ref`, only commits on `origin/<ship.pr_base>` or origin's default branch are tagged; a release commit found only on a feature branch is skipped with a warning naming `--ref <sha>` |
| `--pyproject PATH`, `-f` | `pyproject.toml` to follow; its repository is the one tagged (default: `pyproject.toml`) |
| `--backfill` | Tag every version in the history that has no tag, not just the version at `--ref` |
| `--push` | Push the tags this run created, in one `git push` (never forced, never other tags) |
| `--release` | Create a GitHub Release per pushed tag: `gh release create v<version> --verify-tag --generate-notes`, notes starting at the previous tag. An existing release is skipped |
| `--dry-run` | List the tags without creating, pushing or releasing anything |
| `--no-fetch` | Use the local copy of `--ref` as it is |

A version that lands more than once (a revert, a re-release) is tagged at its
first appearance, with a warning naming the later commits. The command exits
1 when a tag, the push or a release fails.

**Examples:**

```bash
# What would be tagged on dev, from the first release on
fraisier version tag --ref origin/dev --backfill --dry-run

# Tag and push every missing version
fraisier version tag --ref origin/dev --backfill --push

# After a PR ship that did not wait for the merge
fraisier version tag --push
```

---

## Observability Commands

### fraisier history

Show deployment history as a table.

```bash
fraisier history [--fraise NAME] [--environment ENV] [--limit N]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--fraise NAME` | Filter by fraise name |
| `--environment ENV` | Filter by environment |
| `--limit N` | Number of entries to show (default: 20) |

**Examples:**

```bash
fraisier history
fraisier history --fraise my_api
fraisier history --fraise my_api --environment production --limit 50
```

---

### fraisier stats

Show deployment statistics: success rate, average duration, and more.

```bash
fraisier stats [--fraise NAME] [--days N]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--fraise NAME` | Filter by fraise name |
| `--days N` | Number of days to include (default: 30) |

**Examples:**

```bash
fraisier stats
fraisier stats --fraise my_api
fraisier stats --fraise my_api --days 7
```

---

### fraisier webhooks

Show recent webhook events.

```bash
fraisier webhooks [--limit N]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--limit N` | Number of events to show (default: 10) |

**Examples:**

```bash
fraisier webhooks
fraisier webhooks --limit 50
```

---

### fraisier metrics

Start a Prometheus metrics exporter endpoint.

```bash
fraisier metrics [--port PORT] [--address ADDR]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--port PORT` | Port to listen on |
| `--address ADDR` | Address to bind to |

**Examples:**

```bash
fraisier metrics
fraisier metrics --port 9090
fraisier metrics --port 9090 --address 0.0.0.0
```

---

## Provider Commands

### fraisier providers

List all available deployment providers.

```bash
fraisier providers
```

The built-in providers are: `bare_metal` and `docker_compose`.

---

### fraisier provider-info

Show detailed information about a specific provider.

```bash
fraisier provider-info TYPE
```

**Arguments:**

- `TYPE` (required) -- Provider type (e.g., `bare_metal`, `docker_compose`).

**Examples:**

```bash
fraisier provider-info bare_metal
fraisier provider-info docker_compose
```

---

### fraisier provider-test

Run pre-flight checks for a provider to verify connectivity and configuration.

```bash
fraisier provider-test TYPE [-f CONFIG]
```

**Arguments:**

- `TYPE` (required) -- Provider type.

**Options:**

| Option | Description |
|--------|-------------|
| `-f CONFIG` | Path to a provider configuration file |

**Examples:**

```bash
fraisier provider-test bare_metal
fraisier provider-test docker_compose -f docker-provider.yaml
```

---

## Diagnostic Commands

These commands isolate individual deployment components for debugging. Run them when a
deployment fails to identify exactly which step is broken.

### fraisier test-git

Test git operations: bare repo existence, remote reachability, current and latest versions.

```bash
fraisier test-git FRAISE ENVIRONMENT
```

**Examples:**

```bash
fraisier test-git my_api production
```

---

### fraisier test-install

Run the `install.command` (e.g. `uv sync --frozen`) in `app_path` and report the result.

```bash
fraisier test-install FRAISE ENVIRONMENT
```

**Examples:**

```bash
fraisier test-install my_api production
```

---

### fraisier test-health

Perform one health check against `health_check.url` and report the HTTP status and response.

```bash
fraisier test-health FRAISE ENVIRONMENT
```

**Examples:**

```bash
fraisier test-health my_api production
```

---

### fraisier test-database

Open a connection using `database_url` and verify the database is reachable and the schema
is in the expected state.

```bash
fraisier test-database FRAISE ENVIRONMENT
```

**Examples:**

```bash
fraisier test-database my_api production
```

---

### fraisier test-wrapper

Verify that the systemctl wrapper script is present, executable, and that the sudoers rule
allows the deploy user to invoke it.

```bash
fraisier test-wrapper FRAISE ENVIRONMENT WRAPPER_TYPE COMMAND [ARGS...]
```

**Arguments:**

- `FRAISE` (required) -- Name of the fraise.
- `ENVIRONMENT` (required) -- Target environment.
- `WRAPPER_TYPE` (required) -- `systemctl` (the only supported type).
- `COMMAND` (required) -- Command to test (e.g. `restart`).

**Examples:**

```bash
# Test that the deploy user can restart the service via wrapper
fraisier test-wrapper my_api production systemctl restart
```

---

## Ship Commands

### fraisier ship

Bump the version and ship: commit, push, and optionally open a pull request or deploy.

```bash
fraisier ship patch|minor|major [OPTIONS]
```

**Arguments:**

- `patch|minor|major` (required) -- The version component to bump.

**Options:**

| Option | Description |
|--------|-------------|
| `--no-bump` | Skip the version bump |
| `--dry-run` | Show what would happen without making changes |
| `--no-deploy` | Skip deployment after merging |
| `--pr` | Open a pull request instead of pushing directly |
| `--pr-base BRANCH` | Base branch for the pull request (default: `main`) |
| `--skip-checks` | Skip pre-ship checks (lint, tests) |
| `--version-file PATH` | Path to a custom `version.json` |
| `--pyproject PATH` | Path to a custom `pyproject.toml` |
| `--no-tag` | Do not tag the shipped version (overrides `ship.tag`) |
| `--merge-timeout SECONDS` | With `--pr --auto-merge --wait-deploy`: how long to wait for the merge before tagging (default: 1800) |
| `--format text\|json` | Output format. `json` is supported on `--dry-run` only; emits `{version: {old, new, bump_type}, dry_run: true, ...}`. |

**Examples:**

```bash
# Bump patch, commit, push, deploy
fraisier ship patch

# Bump minor, open a PR to main
fraisier ship minor --pr

# Bump major, dry run
fraisier ship major --dry-run

# Ship without bumping (e.g. docs-only change)
fraisier ship patch --no-bump
```

#### Tags

`ship` tags the shipped version as `v<version>` (annotated) on the commit that
lands it on the branch, unless `--no-tag` or `ship.tag: false`:

- **Direct push** (no `--pr`): the release commit, pushed right after the
  branch. With `--no-bump`, the commit where the version first appeared.
- **PR**: the commit the merge leaves on the base branch, not the local
  release commit, which a squash merge discards. `ship` creates it only when it
  waits for the merge, i.e. with `--auto-merge --wait-deploy`: it polls the PR
  (up to `--merge-timeout`), fetches the base, checks that `pyproject.toml` at
  the merge commit has the shipped version, then tags and pushes. Otherwise it
  prints the `fraisier version tag` command to run after the merge. It does
  not wait at all when auto-merge is not enabled on the PR (for example
  because the repository refuses it): nothing would merge it, so it warns and
  prints the same command instead of sitting out the timeout.

Only a commit on `origin/<ship.pr_base>` or origin's default branch is tagged.
A direct ship from a feature branch, or a PR merged into another branch, is
not: `ship` warns and prints `fraisier version tag --ref <sha> --push`, which
tags that commit if it really is a release.

A tag that already exists is left where it is. A failure to tag, push or
release never fails the ship: it prints a warning and the exact
`fraisier version tag` command that finishes the job.

With `ship.github_release: true`, each pushed tag also gets a GitHub Release
(`gh release create --verify-tag --generate-notes`). It is off by default
because many projects already publish releases from a tag-push workflow, which
the pushed tag triggers.

### The `ship:` block

Checks run in two phases — `fix` before staging, then `validate` and `test`
together — and a failing phase aborts the ship before anything is committed.

```yaml
ship:
  pr_base: main            # PR target; also the base triggers compare against
  parallel: true
  tag: true                # tag v<version> where the version lands (default)
  github_release: false    # also `gh release create` each pushed tag
  checks:
    - name: ruff
      command: [uv, run, ruff, check, .]
      phase: fix
    - name: pytest
      command: [uv, run, pytest, -q]
      phase: test
      timeout: 600
    - name: schema-gate
      command: [uv, run, check-migrations]
      phase: validate
      triggers: ["db/**"]   # only when a matching file changed
```

#### `triggers:` — what counts as changed

A check with no `triggers:` always runs. One with `triggers:` runs when any
changed file matches any pattern. The changed set is the **union** of:

- **committed** changes on this branch — `merge-base(HEAD, base)..HEAD`
- **working-tree** changes — staged and unstaged

Both halves matter. Checks run *before* `git add --update`, so uncommitted work
has to count; and committing before `ship` is normal — `git add --update` stages
only tracked files, so a new file must be committed by hand. Before v0.62.0 only
the working tree was consulted, so a committed changeset left a clean tree, an
empty changed set, and **every** triggered check silently skipped (#346).

Untracked files are **not** included. `fraisier ship` already fails outright on
untracked files under `db/migrations/`, so the dangerous case is covered without
letting a scratch file in the tree run unrelated checks.

The base is resolved in this order:

1. `--pr-base` if passed, else `ship.pr_base`
2. `origin/HEAD` — origin's default branch, a local lookup needing no network
3. otherwise **undetermined**

An undetermined base runs **every** triggered check and says so. "I cannot tell
what changed" must never resolve to "nothing changed": a check that runs
unnecessarily costs time, and one that skips silently costs you the gate.

If you see the undetermined note on every run, set `ship.pr_base`, or
`git remote set-head origin -a` to give `origin/HEAD` something to resolve to.

#### Pattern matching

Patterns use Python's `fnmatch`, where **`*` crosses `/`** — so `db/*` matches
`db/migrations/001.sql`, which a gitignore-literate reader would not expect. It
over-matches rather than under-matches, so a check runs more often than the
pattern suggests. That is the safe direction and it is left as it is
deliberately; write `db/**` if you mean "anything under `db/`", and read a bare
`*` as "anything at all after this point".

#### Reading the output

```
  note could not determine changed files (no ship.pr_base configured and origin/HEAD does not resolve) — running all 2 triggered check(s)
  skip schema-gate — no file matched db/** (vs origin/main, 3 file(s) changed)
  pass ruff (0.4s)
  FAIL pytest (12.1s)
```

A `skip` line names the patterns that did not match, the base it compared
against, and how many files changed — enough to tell "correctly skipped" from
"skipped because the base was wrong". A skipped check is never counted as a
pass.
