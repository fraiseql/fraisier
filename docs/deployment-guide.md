# Fraisier Deployment Guide

This guide walks through setting up and operating Fraisier deployments on a Linux server —
from first install through day-to-day operations.

---

## Prerequisites

- Linux server (Ubuntu 22.04+, Debian 12+, or similar)
- Python 3.14+
- Git
- systemd
- sudo access for the initial setup

---

## Installation

```bash
pip install fraisier
```

Verify:

```bash
fraisier --version
```

---

## Configuration: fraises.yaml

`fraises.yaml` is the single source of truth for your deployment configuration. Fraisier
searches for it in the current directory, `./config/`, `/opt/<project_name>/`, or the path
set in `$FRAISIER_CONFIG`.

### Minimal example

```yaml
name: myapp

git:
  provider: github
  github:
    webhook_secret: !envvar FRAISIER_WEBHOOK_SECRET

scaffold:
  deploy_user: fraisier       # system user that runs deployments
  output_dir: scripts/generated

fraises:
  my_api:
    type: api
    environments:
      production:
        branch: main
        clone_url: https://github.com/org/my-api.git
        git_repo: /var/lib/fraisier/repos/my-api.git   # local bare repo
        app_path: /var/www/my-api                       # git worktree
        systemd_service: my-api.service
        install:
          command: [uv, sync, --frozen]
          user: myapp            # run install as application user
        service:
          user: myapp
          exec: "/var/www/my-api/.venv/bin/gunicorn myapp.wsgi"
          port: 8000
        health_check:
          url: http://localhost:8000/health
          timeout: 30
          retries: 5
        database:
          framework: django  # or alembic, peewee, confiture
          name: myapp_prod
          django:
            settings_module: myapp.settings

branch_mapping:
  main:
    fraise: my_api
    environment: production
```

### How secrets work

Use the `!envvar VAR_NAME` YAML tag in `fraises.yaml`. The tag parses into a placeholder
whose `os.environ['VAR_NAME']` lookup is deferred to consumption time; subcommands that do not
enter the relevant section run without the env tag set. Missing variables raise
`ConfigurationError` at the consumer boundary, naming the full YAML key path of the placeholder.
For a pre-deploy CI gate that wants every variable materialized in one pass, run
`fraisier validate --resolve-envvars`. Never commit actual secrets. A typical environment file at
`/etc/myapp/prod.env`:

```bash
FRAISIER_WEBHOOK_SECRET=<min 32 chars, random>
DATABASE_URL=postgresql://myapp:pass@localhost/myapp_production
DATABASE_ADMIN_URL=postgresql://postgres@/postgres?host=/var/run/postgresql
```

`${VAR}` shell-style substitution is supported **only** inside the `notifications:` and
`hooks:` blocks (expanded at fire time by their dispatchers). Use `!envvar` for everything
else — most consumers read the YAML value literally and will not expand `${VAR}`.

### Bytecode and startup time

If your `install.command` is `uv sync`, add `--compile-bytecode`:

```yaml
install:
  command: [uv, sync, --frozen, --compile-bytecode]
  user: myapp
```

**Why.** `uv sync` does not byte-compile by default, and since v0.50.1 every
generated app unit sets `Environment=PYTHONDONTWRITEBYTECODE=1` — so without the
flag the venv holds no `.pyc` and nothing ever writes one. Every service start
then recompiles the whole imported dependency tree from source.

Measured on a FastAPI + SQLAlchemy + psycopg app (49 MB site-packages, plus a
612 KB app package), median of 11 runs:

| install | app unit | median start |
|---|---|---|
| `uv sync` | `PYTHONDONTWRITEBYTECODE=1` | **1005 ms** |
| `uv sync --compile-bytecode` | `PYTHONDONTWRITEBYTECODE=1` | **612 ms** |
| both compiled (no env var) | — | 565 ms |

`--compile-bytecode` recovers ~88% of the difference for **+151 ms** on a fresh
`uv sync`, +62 ms on a no-op re-sync, and +19 MB of disk. The residual ~47 ms is
your own app package, which `uv` does not compile because an editable project's
source lives outside the venv. The cost scales with source volume, not package
count — on this hardware roughly 13 MB of source per second.

**The two settings compose; they do not conflict.** `PYTHONDONTWRITEBYTECODE`
disables bytecode *writing* only — a cache already on disk is still read. So the
`.pyc` are written once, at install time, by the **install user**, and the app
process never writes any. That is strictly safer than the pre-v0.50.1 behaviour:
the third-identity `__pycache__` that blocked `uv sync --frozen` can no longer
appear at all. Those install-user-owned `.pyc` are also excluded from the
stale-cache sweep, which only removes caches owned by someone *other* than the
venv's owner.

`fraisier doctor` warns when a `uv sync` install command is missing the flag —
see [`install_compile_bytecode`](doctor.md#check-catalog). It is advisory: this
is startup latency, not correctness.

**When not to bother.** A short-lived or rarely-restarted service, or a small
dependency tree, will not notice 400 ms. Measure your own startup before
changing anything — the numbers above are one app on one machine, and the ratios
transfer better than the milliseconds.

---

## What `timeout:` guarantees

```yaml
fraises:
  my_api:
    environments:
      production:
        timeout: 900        # seconds for the whole deploy; default 600
```

`timeout:` is checked **between steps**, not inside them.

The deploy runs on one thread with a timer beside it. When the budget expires
the timer raises `DeploymentTimeoutExpired` in the deploy thread — and Python
delivers that at the next bytecode boundary. A thread sitting inside a C-level
wait reaches no boundary until the wait returns: a database driver blocked on a
socket, a child process being waited for, a read from a root helper. So:

- **Every step that can carry its own hard bound has one.** Subprocesses get an
  execution timeout; both root-helper sockets are bounded by whatever is left
  of this deploy's budget, so a helper that accepts a connection and never
  answers can no longer hold the deploy — or the per-fraise lock, or the
  `deploying` record — open indefinitely.
- **The database is bounded by the server.** A migration waiting inside libpq
  is the one hang the timer cannot reach, so the deploy hands PostgreSQL its own
  budget: the connection string fraisier gives confiture carries
  `statement_timeout` set to whatever is left of `timeout:`. A stuck migration
  is cancelled by the server, the transaction rolls back, and the deploy fails
  and releases its lock instead of holding it indefinitely.

  ```yaml
  database:
    statement_timeout: auto   # default; `false` to leave it alone, or a number of seconds
  ```

  Only when fraisier supplies the URL. If confiture resolves its own connection
  from `confiture.yaml`, set `statement_timeout` on the deploy role instead.
  Outside a deploy — a CLI migration — there is no budget to inherit and the
  connection is untouched.

- **A step that blocks past the budget with no bound of its own is reported
  when it returns, not interrupted.** `fraisier status` shows the deploy as
  still running, because it is.
- **A timeout that lands inside a rollback is reported as a timeout**, and says
  the previous version may be only partly restored — it is not reported as a
  failed rollback.

## Token providers for authenticated smoke tests

`smoke_tests` (introduced in #204) probes the freshly-deployed service with bearer
credentials after `/health` passes. The v0.21 shape sources the token from
`os.environ` via `!envvar`:

```yaml
smoke_tests:
  - name: authenticated_me
    url: /graphql
    headers:
      Authorization: !envvar SMOKE_TEST_JWT
```

This works when the operator can hold a long-lived JWT in a secrets manager and
export it to the deploy user. It does not work for IdPs that hand out short-lived
tokens that must be acquired at deploy time.

`token_provider:` (introduced in #215, v0.22.0) declares how to acquire the token.
**Absence of the block keeps the v0.21 behavior** — static headers flow through
unchanged. Each provider instance resolves at most once per deploy: smoke tests
that share the same `token_provider:` mapping via a YAML anchor (`&p` / `*p`)
get the same token. Smoke tests that duplicate the block in plain YAML each get
their own resolution call — use anchors when sharing matters. Provider failure
(script crash, IdP 401, network error) raises `DeploymentError` and aborts the
deploy with `status=failed`. **No rollback** is attempted on a token-provider
failure: by this point migrations have run and the service has restarted on the
new code, but a transient IdP issue is not a code regression — rolling back the
whole deploy on every IdP hiccup is the wrong default. Operators investigate
and re-deploy.

### `exec` — run a script

The most common shape: a shell script that knows how to mint a token (vault CLI,
federated assume-role wrapper, internal IdP helper) and prints it on stdout.

```yaml
smoke_tests:
  - name: vault_authenticated
    url: /graphql
    token_provider:
      type: exec
      command: ["/opt/myapp/bin/get-deploy-token.sh"]
      timeout: 10               # seconds; default 10
      # header: Authorization   # default; case-insensitive
      # format: "Bearer {token}" # default
    assert:
      - { json_path: $.data.me.id, not_null: true }
```

The subprocess runs as the deploy user. `argv[0]` is logged at INFO; full argv is
logged only at DEBUG. The resolved token never appears in any log line at any
level. Non-zero exit or timeout raises `DeploymentError` with the exit code and a
truncated stderr tail. `cwd` and `env_passthrough` are deferred — the subprocess
inherits the deploy user's environment, same as the `post_migrate` hook.

### `oauth2_client_credentials`

OIDC machine-to-machine grant. Posts `grant_type=client_credentials` to
`token_url`:

```yaml
smoke_tests:
  - name: oidc_machine
    url: /graphql
    token_provider:
      type: oauth2_client_credentials
      token_url: https://idp.example.com/oauth/token
      client_id: !envvar SMOKE_CLIENT_ID
      client_secret: !envvar SMOKE_CLIENT_SECRET
      audience: https://api.myapp.io  # optional
      scope: "read:me"                # optional
      timeout: 10                     # optional; default 10
```

The `client_secret` is redacted in all log lines (the request URL and grant type
are logged at INFO; a redacted form-body shape at DEBUG). Non-2xx, missing
`access_token`, or network errors raise `DeploymentError`. The token endpoint's
response body is **not** echoed in the error message — some IdPs include the
client_secret in their error envelopes.

### `oauth2_refresh_token`

OIDC refresh-grant. Posts `grant_type=refresh_token`:

```yaml
smoke_tests:
  - name: oidc_refresh
    url: /graphql
    token_provider:
      type: oauth2_refresh_token
      token_url: https://idp.example.com/oauth/token
      client_id: !envvar SMOKE_CLIENT_ID
      refresh_token: !envvar SMOKE_REFRESH_TOKEN
```

**Rotated refresh tokens are discarded.** If the IdP returns a fresh
`refresh_token` in its response, fraisier ignores it. Persisting rotated refresh
tokens is out of scope — the operator owns rotation (e.g. a separate scheduled
rotator that updates the deploy user's secrets file). Fraisier will not write to
your secrets store.

### Header collisions

A smoke test that declares both `headers.<X>` and a `token_provider` whose
`header` is `<X>` is rejected at config-load time with `ConfigurationError`.
Comparison is case-insensitive per RFC 7230 (`Authorization` and `authorization`
collide). Either drop the static header, or change the provider's target with
`token_provider.header:`.

---

## Server Setup (one-time)

You have two paths depending on whether the server is completely fresh or already partially
configured.

### Option A — Bootstrap (recommended for fresh servers)

`fraisier bootstrap` provisions a virgin server end-to-end from your local machine via SSH.
It performs all setup steps in one command and leaves the server ready for the first deploy.

First, add the server hostname to `fraises.yaml`:

```yaml
environments:
  production:
    server: prod.myserver.com
```

Then run:

```bash
fraisier bootstrap --environment production
```

Bootstrap runs 10 idempotent steps (create user → install uv → install fraisier → upload
config → upload scaffold → run install.sh → enable socket → validate). Re-running is safe.

Preview without making changes:

```bash
fraisier bootstrap --environment production --dry-run
```

Once bootstrap reports success, skip straight to [First deployment](#first-deployment).

---

### Option B — Manual setup (server already accessible)

Use this path when you are already SSH'd into the server, or when the server has an
existing partial configuration that bootstrap would overwrite.

#### 1. Generate scaffold files

Scaffold generates all infrastructure files from `fraises.yaml` — systemd units, nginx
configs, sudoers fragments, wrapper scripts, and more.

```bash
fraisier scaffold
```

Review what was generated:

```bash
git diff scripts/generated/
```

For a multi-server setup where each server only needs its own environments:

```bash
fraisier scaffold --server prod.myserver.com
```

#### 2. Preview and install scaffold

```bash
# Preview without changes
fraisier scaffold-install --dry-run

# Install to the system (copies to /etc/systemd/system/, /etc/sudoers.d/, etc.)
sudo fraisier scaffold-install --yes
```

#### 3. Run server setup

```bash
sudo fraisier setup
```

`fraisier setup` performs these steps:

1. Creates `deploy_user` (e.g. `fraisier`) and any application users defined under
   `service.user` in each environment
2. Creates system directories, all owned by the deploy user except `/etc/fraisier/`:
   - `/var/lib/fraisier/` — fraisier's state root
   - `/var/lib/fraisier/repos/` — bare git repositories
   - `/var/lib/fraisier/status/` — deployment status files
   - `/var/lib/fraisier/<project>/scaffold/` — the server-side scaffold tree
     (`scaffold.state_dir`)
   - `/run/fraisier/` — lock files
   - `/etc/fraisier/` — root-owned configuration
3. Copies the rendered scaffold tree into `scaffold.state_dir` and gives it to the
   deploy user — see [Two trees: `output_dir` and `state_dir`](#two-trees-output_dir-and-state_dir)
4. Sets ownership and permissions on `app_path` so the deploy user can write to the
   worktree while the application user owns the running code
5. Configures `git config --global safe.directory` for the app paths
6. Links each environment's `git_repo` as
   `/var/lib/fraisier/repos/<project>_<fraise>_<environment>.git`
7. Installs the sudoers fragment (`/etc/sudoers.d/<project>`, mode `0440`)
8. Installs the application service units and the webhook unit into
   `/etc/systemd/system/`
9. Installs the webhook env file to `/etc/fraisier/<project>.webhook.env`, mode `0640`
10. Installs and enables the nginx gateway and per-environment vhosts
11. Reloads systemd (`systemctl daemon-reload`) and enables the webhook and
    application services
12. Validates the result: `nginx -t`, and every `git_repo` exists

#### Compression

Every HTTPS vhost fraisier renders compresses `application/json` and
`application/graphql-response+json` responses with gzip and brotli (responses
of 1 KiB or more, level 5). Debian's stock `nginx.conf` turns gzip on for
`text/html` alone, so without this an API answered uncompressed.

brotli needs nginx's brotli module, `libnginx-mod-http-brotli-filter`. Debian
12 and 13 and Ubuntu 24.04 package it; Ubuntu 22.04 does not. `install.sh` (and so `sudo fraisier scaffold-install`)
installs it with the other packages, and refuses before changing anything on a
host where nginx neither loads it nor apt can install it. `fraisier setup`
installs no packages, so it refuses unless the module is already loaded. On
such a host, keep gzip and turn brotli off:

```yaml
scaffold:
  nginx:
    brotli: false
```

A bearer token travels in a request header and is not reflected in response
bodies, which keeps compression-based attacks such as BREACH out of reach of
a token-authenticated API. An API that echoes a secret into a compressed
response body should weigh that before relying on the default.

Filter to a specific environment or server:

```bash
sudo fraisier setup --environment production
sudo fraisier setup --server prod.myserver.com
```

### Two trees: `output_dir` and `state_dir`

The two provisioning flows render the same files but keep them in different places,
and the difference matters when you debug either one.

| | `scaffold.output_dir` | `scaffold.state_dir` |
|---|---|---|
| Default | `scripts/generated` (relative to CWD) | `/var/lib/fraisier/<project>/scaffold` |
| Purpose | what **you** render and review before installing | what the **machine** reads at deploy time |
| Written by | `fraisier scaffold`, `fraisier setup` | `fraisier bootstrap`, `fraisier setup`, every config-changing deploy, and the first deploy after a fraisier upgrade (rendered, not installed) |
| Read by | `fraisier setup` (its install sources) | the root scaffold-install helper, the unit staleness check |

`fraisier setup` installs from `output_dir` on purpose: that is what makes the manual
flow reviewable. You render into a directory, read the diff, and install exactly what
you read. It *also* copies that tree into `state_dir` and gives it to the deploy user,
because the deploy path never looks at `output_dir`. A config-changing deploy
re-renders into `state_dir` as the deploy user, and the root scaffold-install helper
reads that render from the `state_dir` named in the root policy
(`/etc/fraisier/<project>/root-policy.json`, written by
`sudo fraisier scaffold-install`). The copy gives the helper and the staleness check
a tree to read before the first config-changing deploy writes one.

The webhook env file is the one rendered file **not** copied into `state_dir`. It
holds `FRAISIER_WEBHOOK_SECRET` and belongs only at
`/etc/fraisier/<project>.webhook.env`, installed mode `0640`.

`fraisier bootstrap` skips `output_dir` entirely. It renders into a temporary
directory locally and uploads straight into `state_dir` on the server. There is nothing
to review on the server, because you are not working on the machine being provisioned.

---

## The Git Model: bare repo + worktree

Fraisier does not use `git pull` in the traditional sense. It uses:

- **Bare repository** (`git_repo`): a local mirror of the remote, e.g.
  `/var/lib/fraisier/repos/my-api.git`. This is never modified by the application.
- **Worktree** (`app_path`): the checked-out application code, e.g. `/var/www/my-api`.
  Only Fraisier writes here, via `git checkout`.

On every deployment:

```
git -C /var/lib/fraisier/repos/my-api.git fetch origin
git --work-tree=/var/www/my-api --git-dir=.../my-api.git checkout -f origin/main
```

This means:
- Rollback is instant — it just checks out the previous SHA
- The previous SHA is the environment's own: each successful deploy (or
  rollback) records its commit as `refs/fraisier/deployed/<fraise>/<environment>`
  in the bare repo. The repo's `HEAD` is shared by every environment of the
  fraise and moves with each of their deploys, so it is not used, except for an
  environment deployed before that record existed whose worktree still holds it
- There is no risk of merge conflicts or dirty state in the worktree
- The bare repo is the only copy on disk that tracks history

The bare repo is created automatically on first deploy from `clone_url`.

---

## First Deployment

### 1. Validate readiness

```bash
fraisier validate
fraisier validate-deployment my_api production
```

`validate-deployment` checks that the bare repo exists or is fetchable, credentials are set,
wrapper scripts are present, and systemd services are known.

### 2. Deploy

```bash
fraisier deploy my_api production
```

The deployment sequence:

1. **Git fetch + checkout**: fetches from `clone_url`, checks out `branch` into `app_path`.
2. **Install dependencies**: runs `install.command` (e.g. `uv sync --frozen`) in `app_path`,
   optionally as `install.user` via `sudo -u`. If `install.user` differs from `deploy_user`,
   fraisier ensures `.venv` is owned by `install.user` before running (prevents permission
   errors if the directory was previously written by the deploy user).
3. **Config sync**: copies `fraises.yaml` from the git worktree to the path set in
   `FRAISIER_CONFIG` (injected into the deploy daemon by the systemd unit — defaults to
   `/opt/fraisier/fraises.yaml`). Detects whether the file changed using a SHA-256 hash. If
   changed, regenerates and installs scaffold automatically.
4. **Database migrations**: runs the configured strategy (see below).
5. **Service restart**: calls `systemctl restart` via the restricted wrapper script.
6. **Health check**: polls `health_check.url` with exponential backoff until the service
   responds healthy or retries are exhausted.
7. **Auto-rollback on failure**: if the health check fails and this environment has a
   previous SHA (see above), Fraisier undoes migrations, checks out the old SHA, restarts
   the service, and marks the deployment as `ROLLED_BACK`. A failed first deploy has no
   previous SHA and is reported `FAILED`: the clone's default branch was never deployed.

### 3. Monitor progress

```bash
# Live status
fraisier status my_api production

# All fraises at once
fraisier status-all

# Recent deployments
fraisier history --fraise my_api --limit 10
```

---

## Database Migration Strategies

### Framework support

Fraisier supports major Python migration frameworks:

| Framework | Command | Use case |
|---|---|---|
| **Django** | `python manage.py migrate` | Django projects |
| **Alembic** | `alembic upgrade head` | SQLAlchemy projects |
| **Flask-Migrate** | `alembic upgrade head` | Flask + SQLAlchemy |
| **Peewee** | Custom migration runner | Peewee ORM |
| **Confiture** | `confiture migrate up` | FraiseQL or custom schemas |

Fraisier handles framework-specific migration commands automatically.

### Irreversible migrations

A `migrate` deploy refuses a pending migration that `migrate down` cannot undo,
before anything applies, unless the environment says otherwise:

```yaml
fraises:
  my_api:
    environments:
      production:
        allow_irreversible: true    # default: false
```

From confiture 1.40 (fraisier 0.92.0) that refusal also covers a `.py`
migration whose `down()` does nothing — absent, `pass`, `...`, a docstring, a
bare `return` or `raise NotImplementedError`. Before, such a migration applied,
and a later `migrate down` deleted its ledger row while leaving its changes in
place. Give it a real `down()`, or set `allow_irreversible: true`.

The refusal is confiture's verdict, read by fraisier's preflight before the
pre-migrate dump runs, so a `.py` migration and a `.sql` one are judged alike.
`--no-rollback` does not lift it: that flag only turns off the rollback after a
failed health check.

### Unfinished backfill placeholders

From confiture 1.42, `confiture migrate diff --generate` writes a change that
existing rows could refuse (a `NOT NULL` column nothing fills, `SET NOT NULL`,
an added UNIQUE, primary key or CHECK, a narrowing type change) around a
placeholder for the author to finish:

```sql
-- confiture:backfill tb_user.email
```

A deploy refuses a pending migration that still carries one, before anything
applies. Replace the placeholder with the statements that fix the rows it
names, or with `-- confiture:backfill none` when no row needs it. No setting
overrides this, `allow_destructive` included: the file is unfinished.

### Refreshing staging from pgBackRest (`restore.source: pgbackrest`) (#424)

A `restore_migrate` environment refreshes from a `pg_dump` archive by default. If
production is already protected with [pgBackRest](https://pgbackrest.org), that
means running two backup systems: the WAL archive for disaster recovery and a
nightly logical dump kept only so staging can be refreshed. `restore.source:
pgbackrest` refreshes staging from the backup production already makes, with a
`--delta` restore that rewrites only the files that changed — and so makes the
nightly refresh a daily restore test of the disaster-recovery backup.

```yaml
database:
  name: myapp                 # the name INSIDE the backup — see below
  strategy: restore_migrate
  admin_url: postgresql://postgres@localhost:5433/postgres   # the staging cluster
  restore:
    source: pgbackrest        # default: dump
    pgbackrest:
      stanza: main
      repo: 1
      cluster: 18/staging     # <major>/<name>, as `pg_lsclusters` lists it
      target: latest          # or an instant with an offset: "2026-10-01 14:18:37+00"
      timeout_seconds: 21600  # restore and cluster start; default 6h
    target_owner: myapp_user  # optional, as for a dump
    create_template: true     # optional, as for a dump
```

The config loader checks the block, so `fraisier validate` and every other
command refuse a bad one: stanza, repo and cluster are required, the
cluster is `<major>/<name>`, a `target` is `latest` or an instant **with an
offset** (without one pgBackRest reads it in the server's own zone, a different
instant on every host), and unknown keys are refused — a misspelt `targt:` would
silently restore `latest`. A `restore.pgbackrest` block under the default `dump`
source is an error rather than a setting that quietly does nothing.

**What a refresh does**, in order, under the same per-fraise deployment lock as a
dump restore:

1. Reads `pgbackrest info` through the helper and chooses the backup — the one that
   stopped last for `latest`, or the latest that stopped before an instant — and
   **applies `max_age_hours` to its stop time** (not for an instant: an old backup
   is the point of a point-in-time refresh). Its label, kind, stop time and size are
   logged while the cluster is still up. The migration preflight reads a `pg_dump`
   archive and a physical restore has none, so it is skipped and the log says so.
2. Stops the service, then the staging cluster.
3. `pgbackrest restore --delta --archive-mode=off --set=<label>` into the
   cluster's data directory (`--type=time --target=… --target-action=promote` for an
   instant). The label is the one chosen in step 1, so the backup that was
   validated is the backup that is restored.
4. Starts the cluster and waits for recovery to end.
5. **Verifies, and fails closed** (below), then runs the rest of the usual chain:
   `REASSIGN OWNED` if `target_owner` is set, the pg_tviews rebuild (a physical
   restore empties every UNLOGGED TVIEW — see [TVIEWs after a restore](#tviews-after-a-restore-or-a-failover-422)),
   the rollback template, `migrate up`, the schema floor, the actuation receipt
   (which names `pgbackrest:<stanza>/<label>`) and the service start.

The log reports the label and stop time, the number of files rewritten out of the
total, and the duration of each phase (`restore_duration_seconds{phase=…}` for
`pgbackrest_restore`, `cluster_start`, `recovery` and `safety`). pgBackRest prints
only the whole backup's size, never the delta, so the rewritten **bytes** are an
estimate summed from the sizes its detail log gives (rounded, e.g. `824KB`); the
file counts are exact.

**It fails closed.** The restored cluster is a copy of production, and one that
archives into production's repository would corrupt the disaster-recovery
timeline. So after the restore:

- `SHOW archive_mode` must be `off` — what the server is *running with*, not what
  was written to a file: a command-line setting beats `postgresql.auto.conf`, which
  is where pgBackRest writes it;
- `restore_command`, `primary_conninfo` and the recovery targets are reset with
  `ALTER SYSTEM RESET` and a reload, then **read back**; pgBackRest leaves them in
  `postgresql.auto.conf` after promotion;
- no `recovery.signal` or `standby.signal` may remain;
- the database named by `database.name` must exist in the restored cluster.

Any failure from the moment the cluster is stopped — those checks, a failed
restore, a cluster that will not start, recovery that never ends — **stops the
cluster again and leaves the application service stopped**: neither `fraisier db
restore` nor a failed deploy restarts it against a half-restored copy. The error
says so (`Failed closed: the cluster was stopped and the service was not started`).
A `--delta` restore re-checks every file, so repeating it once the cause is fixed
is safe. A failure *before* the cluster is touched (no such stanza, a backup that
is too old, an unreachable helper) is an ordinary error and the service restarts.

**Prerequisites and what to know:**

- **A dedicated staging cluster**, Debian/Ubuntu style (`pg_lsclusters` lists it;
  RHEL-style hosts are not supported). A physical restore replaces **every
  database in the cluster** — and production's **roles and password hashes come
  across with it**, which is a security consideration for who can reach staging.
  The config loader refuses a cluster named by two environments on one host, and
  another database reached through the same `host:port`.
- **`database.name` is the name inside the backup**: a physical restore carries
  production's databases under production's names.
- The stanza and repository must be readable from the staging host (its own
  `pgbackrest.conf`). `admin_url` is a superuser connection to the **staging**
  cluster.
- **A root helper, per fraise and environment.** Stopping and starting a cluster
  needs root, and deploy units are `NoNewPrivileges`, so there is no `sudo`. A
  socket-activated helper (`fraisier-<project>-<fraise>-<env>-pgbackrest-helper`)
  does it. Its request names an operation and nothing else — no path, argv, cluster
  or stanza — and the helper's stanza, repository, cluster and target are baked into
  its unit by `scaffold`, so its authority is fixed when it is installed and visible
  in `systemctl cat`. Since #433 only an operator installs or changes this unit: a
  deploy whose render changes it stops as pending until the operator runs
  `sudo fraisier scaffold-install` ([security](security.md#root-helpers)). What also protects a cluster from a wrong or hostile
  `cluster:` is the helper's **own** refusal, from root-owned configuration, of any
  cluster whose configuration archives into its stanza — the stanza's source, in
  practice production — as well as of a root-owned cluster, a running one, or a
  data directory that is not a directory. (It recognises an `archive_command` that
  names the stanza; a wrapper script that hides it would not be caught.) The data
  directory is read from `pg_lsclusters`; pgBackRest runs as the cluster's owner.
  It is installed by `fraisier scaffold && sudo fraisier scaffold-install --yes`,
  and `fraisier doctor` (`pgbackrest_helper`) says which environments lack it.
- **`admin_url` must reach the cluster being restored.** The safety checks, and
  `ALTER SYSTEM RESET`, run against it, so before anything is stopped (and again
  before anything is changed) the data directory the server behind it reports must
  be the one the helper restores — otherwise the refresh refuses.
- **The restored copy is production's.** Everything in it came across: roles and
  password hashes, but also whatever production's databases *do* by themselves —
  `pg_cron` jobs, logical-replication subscriptions, `postgres_fdw` user mappings,
  `dblink` connections. Nothing neutralises them before the first start; review
  them for staging.
- **Operational caveats.** A deploy's `timeout:` (default 600s) must cover the
  refresh if deploys, not only the nightly `fraisier db restore` timer, run it.
  Running `scaffold-install` *during* a refresh stops the helper's service, which
  kills the restore in flight; a `--delta` restore is safe to repeat. Removing
  `restore.source: pgbackrest` does not uninstall an installed helper, and nothing
  reports it. The helper's unit is sandboxed as far as I could verify
  (`ProtectSystem=full`, no `ProtectHome`, no capability bounding) — it has not been
  run under a real systemd.
- The integration test runs the real source, client, socket, helper operations and
  pgBackRest against two real clusters in Docker; it has **not** run the helper
  under a real systemd (socket activation and the unit's sandbox — the unit is
  `ProtectSystem=full` because the data directory is only known at run time).

### Running migrations manually

```bash
# Apply pending migrations
fraisier db migrate my_api -e production

# Roll back one step
fraisier db migrate my_api -e production -d down
```

### Template copies: `template_strategy` (#479)

Every template copy fraisier makes is a `CREATE DATABASE … TEMPLATE …`: a
restore's rollback template (step 8 of `restore_migrate`, `restore.create_template`),
the rollback that recreates the database from it, rebuild's snapshot
(`database.create_template`) and `fraisier db reset`. From PostgreSQL 15 that
statement copies with `WAL_LOG` by default, which writes every block of the
source through WAL. fraisier asks for `FILE_COPY` instead, which copies the
database directory with one checkpoint on each side and writes almost no WAL.

```yaml
database:
  strategy: restore_migrate
  restore:
    create_template: true
    template_strategy: file_copy   # default; or wal_log
---
database:
  strategy: rebuild
  create_template: true
  template_strategy: file_copy     # default; also what `fraisier db reset` uses
```

`restore.template_strategy` governs the restore's template and the rollback from
it; `database.template_strategy` governs rebuild's snapshot and `db reset`. Each
takes `file_copy` or `wal_log`, and the config loader refuses anything else.

Measured on PostgreSQL 17, a 3.7 GB database: `WAL_LOG` took 9–11 s and wrote
3.7 GB of WAL over 6 checkpoints; `FILE_COPY` took 3 s and wrote 5 kB. On a 98 GB
staging restore the `WAL_LOG` copy took 1,666 s, a third of the run, with the
service still stopped.

- **Below PostgreSQL 15** fraisier omits the strategy: there it is always a file
  copy, and the server refuses the option (`option "strategy" not recognized`).
  The version is read on the connection that runs the `CREATE DATABASE`, so the
  `psql` client may be any version from 10.
- **`wal_log`** runs plain `createdb -T`, exactly what fraisier ran before 0.90.0.
  Choose it when the two checkpoints cost more than the WAL: `FILE_COPY`'s
  checkpoints flush every dirty buffer in the cluster, so on a busy shared
  cluster, or for a template of a few MB, `WAL_LOG` can be the cheaper copy.
- Either way the source must have no other session. Every site terminates the
  source's backends first; one that reconnects fails the copy with
  `source database "…" is being accessed by other users`.

`fraisier.testing`'s per-test clones are unchanged (`WAL_LOG` from 15): they copy
small templates many times, where `FILE_COPY` measured slower (62–83 ms against
49–62 ms for 8 MB).

### When a restore takes its rollback template: `restore.template` (#481)

Step 8 of `restore_migrate` copies the whole restored database, so a failure
later in the run can put it back: a failing migration, the table-count floor
(step 10), the empty-TVIEW check (step 10.4), a service that does not start
(step 11). On a large database that copy is most of the run. It is only needed
when `confiture migrate down` cannot undo what the run is about to apply.

```yaml
database:
  strategy: restore_migrate
  restore:
    create_template: true
    template: auto        # the default with create_template; or always, never
```

| `template` | step 8 | rollback after a failure |
|---|---|---|
| `auto` | copies only when a pending migration needs it | onto the template if taken, else `migrate down` |
| `always` | copies every run (before 0.91.0, `create_template: true`) | onto the template |
| `never` | never copies | `migrate down` |

With neither key set there is no template, as before. `create_template: true`
means `auto`. A `template` that contradicts `create_template` is refused at load:
`create_template: false` with `auto` or `always`, or `create_template: true` with
`never`.

**How `auto` decides.** Right after the restore, fraisier runs confiture's static
`migrate preflight --format json --scope pending` against the restored database.
The pending set it judges is exactly what `migrate up` will apply, and the
payload's `reversible` verdict says whether `migrate down` can undo all of it.
Step 8 is skipped when nothing is pending, or when `reversible` is `true` and no
pending migration:

- lacks a `.down.sql` (`PFLIGHT_MISSING_DOWN`), or is a `.py` migration whose
  `down()` does nothing (`PFLIGHT_DOWN_EMPTY`);
- is a `.py` migration at all (`PFLIGHT_DOWN_UNVERIFIED`): confiture reads its
  `down()` from the source but cannot know what the code does;
- is not transactional (`PFLIGHT_NON_TRANSACTIONAL`), so it can stop half
  applied, where its own down does not fit;
- is gated as destructive (`PFLIGHT_DESTRUCTIVE_GATED`) or declares
  `-- confiture:irreversible` (`PFLIGHT_IRREVERSIBLE`);
- could not be parsed (`PFLIGHT_UNPARSEABLE`);
- has a change whose `change_set` tier is anything but `additive`, `reversible`
  or `lock_risky`. A `destructive` or `irreversible` tier, such as a dropped
  column, loses data its down cannot bring back; an absent tier means confiture
  could not classify the change.

Anything else takes the template, and so does every doubt: a preflight that
cannot run or returns no JSON, a payload not scoped to `pending`, or one without
a `reversible` verdict. The reason names each migration that forced the copy,
for example `002 has an empty down, is unclassified (python_migration)`.

**Without a template, the rollback is `migrate down`** over exactly the
migrations this run applied. Down scripts are untested code where a template is
an exact copy. If one fails, the deploy reports `rollback_failed` and leaves the
service as it is. On staging the worst case is a broken database until the next
restore. Choose `always` to keep the copy on every run.

The rollback runs on the deploy path, a `restore_migrate` deploy. `fraisier db
restore` and the timer that runs it have never rolled back: a failed run there
restarts the service and leaves the database for the next restore, template or
not.

**Where the decision is recorded.** The log says `Rollback template: taken — 002
has no down` or `Rollback template: not taken — no pending migration`. `fraisier
db restore` prints the same line. The restore receipt keeps it too
(`template_taken`, `template_reason`), so `fraisier db receipt` (and `--json`)
can say the next morning whether last night's run had a copy to fall back on.

### Rebuild strategy: template version stamp

When `database.strategy: rebuild` and `database.create_template: true`, fraisier
writes the build-time application version into the source DB's
`public.tb_version.app_version` column immediately **before** cloning the
template. The atomic `CREATE DATABASE … TEMPLATE …` carries the stamp into the
template, so a downstream "reseed from template" endpoint can verify that the
template matches the running application before restoring.

The stamped version is resolved from, in order:

1. `database.app_version` in `fraises.yaml` (explicit override; rarely needed).
   An invalid value here (anything outside `[A-Za-z0-9._+\-]`, including PEP 440
   epoch forms like `1!2.3.4`) is rejected at construction with a `ValueError`
   — typos are not silently accepted.
2. `<app_path>/version.json` `version` field (preferred — written by the
   deployer).
3. `<app_path>/pyproject.toml` `[project].version` (fallback).

If none resolve, or if `public.tb_version` does not exist, or if `tb_version`
exists but contains zero rows, fraisier logs a warning and continues without
stamping. The protection is fail-safe: a missing or mismatched stamp causes
the *consumer* to refuse a reseed, not fraisier to refuse a rebuild.

**Schema requirement**: the stamp UPDATE has no WHERE clause and will silently
no-op on an empty `tb_version`. Projects must seed `tb_version` with at least
one row as part of their schema for the stamp to take effect. Fraisier emits
a distinct warning (`"tb_version is empty …"`) in this case so the
misconfiguration is visible in build logs.

**Upgrade note**: templates built by fraisier versions before this feature
shipped are unstamped. Consumers should either expect a rebuild after upgrade,
or treat missing stamps as "unknown" during a cutover window rather than
rejecting outright.

#### Consumer-side check (worked example)

The stamp lives in the template database, so the consumer must open a
connection targeting the template name — there is no asyncpg API for switching
databases on an existing connection. The example uses plain `asyncpg.connect`
against a DSN whose path is the template name:

```python
import asyncpg
from urllib.parse import urlparse, urlunparse


def _dsn_for_db(base_dsn: str, db_name: str) -> str:
    parsed = urlparse(base_dsn)
    return urlunparse(parsed._replace(path=f"/{db_name}"))


async def reseed_endpoint(
    app_version: str,
    template_name: str,
    base_dsn: str,
) -> None:
    conn = await asyncpg.connect(_dsn_for_db(base_dsn, template_name))
    try:
        stamped = await conn.fetchval(
            "SELECT app_version FROM public.tb_version LIMIT 1"
        )
    finally:
        await conn.close()

    if stamped is None:
        # Either the template was built by a pre-stamping fraisier version,
        # or the project's tb_version is empty. Decide policy:
        # - Strict: reject and require a rebuild.
        # - Lenient (cutover): accept, log a warning.
        raise HTTPException(
            status_code=409,
            detail=(
                f"Template {template_name} has no version stamp. "
                f"Rebuild the template before reseeding."
            ),
        )
    if stamped != app_version:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Refusing to reseed: template {template_name} is stamped "
                f"with app_version={stamped!r} but the running app is "
                f"{app_version!r}. Rebuild before reseeding."
            ),
        )
    # ... proceed with reseed ...
```

Projects using a connection pool can replace the bare `asyncpg.connect` with
their pool's per-DB acquisition pattern (e.g. a registry of pools keyed by
database name) — the SQL is the same.

---

## Migrations that lose data

Confiture 1.2+ generates a migration that loses data — a dropped table or
column, a narrowed type — carrying a `destructive` marker, and **refuses to
apply it** unless it is explicitly allowed. fraisier honours that refusal by
default and aborts the deploy before anything is applied:

```
Destructive migration refused: data is lost when it applies:
20260908000000_drop_legacy.py. Set `allow_destructive: true` on this
environment to apply it anyway.
```

To allow it, say so per environment:

```yaml
fraises:
  my_api:
    environments:
      production:
        allow_destructive: true    # default: false
```

It sits beside `allow_irreversible` and works the same way: an environment-level
key, threaded to the migration strategy. `false` is the default because saying
yes to data loss is an operator decision, not something a deploy should infer.

Both the `migrate` and `restore_migrate` strategies honour it. The check runs
*before* the first migration applies, so a refused deploy leaves the database
exactly as it was — there is nothing to roll back.

## Post-migration verification

Fraisier ships two complementary hooks that run after `confiture migrate` and
before the deployment is reported successful:

| Hook | Runs | Reads | Failure policy |
|---|---|---|---|
| `database.post_migrate_check` | after migrate, before the SQL hooks | the live schema vs the checkout's DDL | `on_critical: fail | warn` |
| `database.post_migrate` | after migrate, before service restart | DB only (no app) | `on_error: halt | warn` |
| `smoke_tests` | after service restart and `/health` passes | the live HTTP app | `on_failure: rollback | halt | warn` |

They solve different problems. `post_migrate_check` asks whether the
migration left the database in the shape the code assumes.
`post_migrate` is for **schema-side** side effects that the migration
tool itself doesn't cover (grant reconciliation, materialized view
refreshes, vendor extension setup). `smoke_tests` is for
**application-side** behavior that an unauthenticated `/health` probe
can't reach (authenticated queries, permission boundaries,
cross-service contracts).

### `database.post_migrate_check`: does live match the DDL? (#395)

A migration can apply cleanly and still leave the database in a shape the
code does not expect. `CREATE OR REPLACE FUNCTION` stores a **PL/pgSQL**
body without resolving what it references, so a DDL file whose function
reads a column the migration never added applies with exit 0 — the deploy
reports success and the error surfaces at that function's next call,
minutes or weeks later, in whichever code path calls first.

The pre-migration dump gate does not catch this and is not wrong to miss
it: it predicts whether the migrations *apply*, and they do. The fault is
in what was applied.

**The gate is on by default.** The block below tunes or declines it; it is
not what switches it on. Until v0.83.0 the gate was opt-in, which meant the
opinionated `on_critical: fail` default protected only projects that had
already gone looking for it. To decline:

```yaml
database:
  post_migrate_check:
    enabled: false
```

```yaml
database:
  database_url: !envvar DATABASE_URL
  strategy: apply
  confiture_config: db/environments/production.yaml   # required — see below
  post_migrate_check:
    enabled: true
    checks: [live-drift]      # live-drift | signatures
    on_critical: fail         # fail | warn
    escalate: []              # warning kinds that must fail the gate
    on_empty: fail            # fail | warn — an empty TVIEW over a populated view
    extra_objects: declared   # declared | all — see "Strays the DDL never declared"
```

The gate builds the schema this checkout would produce (`confiture build
--schema-only`, no database connection, into a temp path that is cleaned
up) and hands it to `confiture migrate validate --check-live-drift`.
Warnings do not fail; only critical drift does.

**It runs after `migrate up`, not before.** `--check-live-drift` grades
the DDL against live and rates "in the DDL, not in live" —
`MISSING_TABLE`, `MISSING_COLUMN` — as critical. A pending migration that
adds a table or a column is, by definition, exactly that. Measured on one
entirely legitimate pending migration: critical drift before `migrate
up`, clean after. A pre-migration gate would abort every deploy carrying
a table-adding migration. Failing closed here is safe because nothing is
serving the new code yet — no rollback is needed — and the
`pre_migrate_dump` gate has already produced the rollback point.

**`confiture_config` must be `db/environments/<env>.yaml`.** `confiture
build` can only be pointed at an environment *name*, which it resolves
under the project directory; a config anywhere else (a root
`confiture.yaml`, say) leaves the gate nothing to build and it refuses.
`fraisier doctor` reports that as `post_migrate_check_buildable` so you
find it before a deploy does.

What that refusal *costs* depends on who asked for the gate. A gate this
block **declares** fails closed, because declaring it is what buys "stop
me". A gate that is merely fraisier's default — no `post_migrate_check`
block at all — reports the refusal loudly and lets the deploy continue,
since the default value of `confiture_config` cannot satisfy `confiture
build --env` by construction and a project that predates the default never
chose either. Real drift fails the deploy either way; only "could not
run" is softened, and only for a gate nobody wrote.

**`on_critical` also governs a gate that could reach no verdict** — a
failed schema build, an unreachable database, a report fraisier cannot
parse. `fail` means "stop me", and a check that did not run has cleared
nothing; `warn` means "tell me, don't stop me", and that intent holds
however the check failed.

**What the build itself said is reported next to the verdict.** A
`confiture build` can warn and still exit 0 — a file its parser could not
read, an object two of its files define — and those are the sentences that
explain a drift verdict rather than leaving you to work backwards from the
object it names. The gate builds with `--warn-duplicates --format json` and
reports whatever the envelope carries:

```
post_migrate_check: 1 critical schema drift item(s) after migration —
CRITICAL missing_column core.tb_widget.label: Column is missing
the build that produced the expected schema said:
  SCHEMA_206 [db/schema/030_legacy.sql]: pglast could not parse it — not
  checked for duplicates
  build_001 [db/schema/010_core.sql]: table core.tb_widget is defined 2
  times in one build (db/schema/010_core.sql, db/schema/020_again.sql);
  wins: conflict
```

They are never drift and never change the verdict — a clean gate logs them
and passes. An ordinary build says nothing, so this adds no per-deploy
noise. Which codes reach you depends on the confiture in use: `build_001`
from 1.0.0, `SCHEMA_206` from 1.6.0 (before that it was console prose the
gate could not keep).

Requires `fraiseql-confiture >= 1.0.0`. Earlier versions read
schema-qualified DDL wrongly — `core.tb_widget` parsed as a table called
`core` — and would fail closed on every deploy of a multi-schema project.

#### `checks: [signatures]` — the overload `CREATE OR REPLACE` leaves behind

Changing a function's parameter type with `CREATE OR REPLACE FUNCTION`
does not replace anything. PostgreSQL treats a different parameter list
as a different function, so the old one stays live and callable, and
whichever call site still matches it keeps running last release's body.
The migration exits 0 and says nothing.

`signatures` compares the routines the checkout's DDL declares against
the ones the database actually has, and fails the gate on any live
overload the source no longer declares — with the `DROP FUNCTION` that
removes it:

```
post_migrate_check: 1 critical schema drift item(s) after migration —
CRITICAL stale_overload core.fn_seen(timestamp without time zone): live
has an overload the source no longer declares (source declares:
core.fn_seen(timestamp with time zone)); remediation: DROP FUNCTION
core.fn_seen(timestamp without time zone);
```

**Which schemas it looks in is derived from your DDL, not configured.**
confiture inspects `public` alone unless told otherwise; fraisier reads
the schema it just built and passes every schema that declares a routine
in it, plus `public`. Adding a schema to the tree therefore needs no
second edit here — and until v0.78.0 this was a bare flag, so on any
project whose routines live in `core`/`app`/`tenant` this check inspected
a schema the project does not use and reported every database clean
(#408).

It reports **stale overloads only**. A routine the DDL declares that the
database does *not* have is `missing_from_db`, which confiture documents
as informational and which does not fail the check — so `signatures` will
not catch a migration that forgot to create a function
(fraiseql/confiture#303).

#### When `live-drift` reports drift that is not drift (#407)

The expected side of `live-drift` is built from the DDL by confiture's
inventory, and that inventory folds only two `ALTER TABLE` subtypes into
a table: `ADD COLUMN` and `ADD CONSTRAINT`. A DDL tree that reaches its
final shape any other way is therefore compared against a schema it does
not describe:

```sql
CREATE TABLE core.tb_widget (id BIGINT PRIMARY KEY, legacy TEXT, ratio INT);
ALTER TABLE core.tb_widget DROP COLUMN legacy;          -- not folded in
ALTER TABLE core.tb_widget ALTER COLUMN ratio TYPE BIGINT;  -- not folded in
```

Apply that file verbatim and the database is correct, but the gate
expects `legacy` to exist and rates its absence **critical** — a failed
deploy with `on_critical: fail`, naming a column rather than the cause.
The two `ALTER COLUMN` forms produce warnings from the same place and
cannot fail the gate.

This is upstream (fraiseql/confiture#301), reproduced on confiture 1.6.0
and 1.10.1. Until it ships, either express the final shape in the
`CREATE TABLE` and leave the transition to a migration — which is where a
column drop belongs anyway, since the DDL tree describes the schema you
want rather than how you got there — or run this gate with
`on_critical: warn`. `fraisier doctor` reports an affected tree as
`post_migrate_check_alter_safe` so you find it before a deploy does.

#### A name confiture will not compare (#505)

confiture supports an identifier only as PostgreSQL writes it bare. From
confiture 1.26.0 that is enforced rather than advised: everywhere confiture
compares or generates a schema — `migrate diff`, `confiture diff`, and the
DDL side of `migrate validate --check-live-drift` — a name needing quotes is
refused outright with `DIFFER_403`, exit 5.

`live-drift` runs that command, so an ORM-shaped schema does not *drift*; it
becomes ungradable:

```sql
CREATE TABLE app.tb_user (
    id BIGINT PRIMARY KEY,
    "createdAt" TIMESTAMPTZ NOT NULL,   -- naming_004: needs quotes
    "userName"  TEXT NOT NULL
);
```

Build a database verbatim from that file and it has zero drift by
construction, yet the gate stops the deploy — with the migrations already
applied, and with `on_critical: fail` that is a failed deploy on a correct
migration.

There is no opt-out flag, and a `confiture lint --baseline` that absorbs the
`naming_003`/`naming_004` findings does **not** absorb this: `lint` reports,
while `diff` and drift refuse. The fix is the rename, in the DDL and in a
migration. Until then, run the gate with `checks: [signatures]`, which
compares no built schema.

Two spellings fail for different reasons, and the distinction is worth
keeping. `naming_004` is everything that merely needs quotes — a capital, a
space, punctuation, a leading digit, a non-ASCII letter, or one of the 101
keywords PostgreSQL cannot read as a bare column name. That last group holds
the surprises: `user` and `order`, but also `left`, `right`, `join`, `like`
and `is`. Not every keyword is one — `between`, `int` and `time` are legal
bare column names, and confiture accepts them. `naming_003` is a name containing a dot, which is worse: it
*misreads* as `schema.name`, so whatever refers to it resolves somewhere
else.

`fraisier doctor` reports an affected tree as
`post_migrate_check_names_conform`, reading the built schema rather than the
DDL files, so you find it before a deploy does. The check is version-gated:
below the release that refuses, it says nothing.

#### An index on a relation the tree does not declare (`DIFFER_406`)

The gate compares the live database with what `confiture build --env` builds
from the environment's `include_dirs`. From confiture 1.35.0, a built schema
whose index sits on a relation it does not declare, or declares only after
that index, is refused with `DIFFER_406`, exit 5. Like `DIFFER_403`, the gate
then could not run, and with `on_critical: fail` the deploy fails after its
migrations applied. Up to 1.34.0, a tree that left the relation out passed
with an `extra_table` warning.

The usual cause is index DDL that FraiseQL generates into its own directory,
beside the files that create the tables. Composing that directory is not
enough. **The order `include_dirs` lists entries in sequences nothing.** The
build groups entries by their `order:` value (default `0`) and sorts each group
by path. So `db/generated/` builds before `db/schema/`, whichever is listed
first. Give the generated directory a higher `order`:

```yaml
# db/environments/production.yaml
include_dirs:
  - db/schema
  - path: db/generated     # index DDL for tables db/schema creates
    order: 10
```

`confiture migrate diff --to-env production` builds its desired side from the
same `include_dirs`, so the same `order` applies there. From confiture 1.36.0 the
`DIFFER_406` hint says this too (confiture#721); 1.35.0's said to list the
fragment "after the file that creates it", which still fails.

#### An index named like one pg_tviews owns (`DIFFER_410`)

From confiture 1.36.0 a TVIEW's indexes are compared like a table's, and
pg_tviews records the indexes it creates itself in
`tviews.registry.managed_indexes` (pg_tviews 0.1.0-beta.27, e.g. `idx_tv_post_id`).
A tree that writes a *different* index under one of those names is refused with
`DIFFER_410`, exit 5: pg_tviews skipped the tree's `CREATE INDEX IF NOT EXISTS`,
so the database never held it. The gate then could not run, as with `DIFFER_406`.
Rename the index. A tree that writes exactly pg_tviews' own index is adopted and
reports nothing.

#### A lost constraint fails the deploy (#412, confiture#506)

`live-drift` reports a dropped foreign key, `CHECK`, `UNIQUE` or primary
key as `missing_constraint`, and a foreign key that kept its name and
changed what it points at as `constraint_mismatch`. **confiture 1.26.0
grades both `critical`**, so each sets `has_critical_drift` and a deploy
running `on_critical: fail` stops on it with nothing asked for:

```
post_migrate_check: 1 critical schema drift item(s) after migration —
CRITICAL missing_constraint core.tb_widget: Constraint
'tb_widget_pid_fkey' on 'core.tb_widget' is declared but missing from the
database
```

Until confiture 1.25.1 both were graded `warning`, `has_critical_drift`
stayed false, and the deploy shipped over the loss unless the config named
the kind in `escalate`. That is why `escalate` exists, and why it no
longer accepts either kind: naming one would be asking for something the
gate already does. A config that still names one is a validation error
rather than a silent no-op — the point of the closed list.

##### Escalating the kinds that are still warnings

A column default that no longer matches, a widened type, a dropped
`NOT NULL` and a dropped plain index are all still graded `warning`, so each is
exit 0 and ships. A dropped **unique** index is not: from confiture 1.35.0 it is
`critical`, and so is a unique index the database holds INVALID (a failed
`CREATE INDEX CONCURRENTLY`), so the deploy stops without being asked.
A materialized view's indexes are compared too, and from confiture 1.36.0 so are
the indexes a tree writes on a TVIEW: a lost unique one is `critical`, a lost
plain one a `warning`. The indexes pg_tviews creates itself are never compared.
`escalate` is how one deploy says a given loss is not acceptable to *it*:

```yaml
post_migrate_check:
  enabled: true
  checks: [live-drift]
  on_critical: fail
  escalate: [missing_index]
```

The kinds `escalate` accepts are exactly the warning-graded ones —
`missing_index`, `default_mismatch`, `type_mismatch`,
`nullable_mismatch`, `tview_option_mismatch`, `extra_object` (only with
`extra_objects: all`), `view_definition_mismatch` (only with a `scratch_url`, see
below) and `object_definition_mismatch`. A name outside that list is a config error rather
than a gate that quietly declines to fire: an operator who writes
`missing_indexes` has asked for a promise, and getting silence instead is
the failure this whole gate exists to avoid. `extra_constraint` is
deliberately not among them — confiture grades it `info`, a constraint the
database has and the DDL does not name is not a loss, and accepting it
here would sell a promise the gate cannot keep.

**Requires `fraiseql-confiture >= 1.26.0`**, which fraisier's dependency
range pins exactly. A dropped index has been reported since 1.0.1 but was
not offered here until the constraint kinds became critical and freed the
list to carry it; before 1.15.0 a dropped foreign key was exit 0 with an
*empty* `drift_items`, so nothing distinguished it from a clean database
(fraiseql/confiture#308, #309).

##### Strays the DDL never declared (`extra_objects`)

A domain, extension, schema or other object the live database holds and the
DDL does not is an `extra_object`. confiture reports one only for a kind the
DDL declares somewhere, and grades it `info`, so by default a stray domain on a
tree that declares no domain is not reported at all and nothing here can stop
on it.

⚠️ A stray **policy** is the exception from confiture 1.50.0: it is `critical`
at either setting, even on a tree that declares no policy, so the gate fails on
it with nothing asked for. A permissive policy OR-ed onto a table's own opens
every row. Up to 1.49.0 it was `info` (or nothing), and the deploy passed.

```yaml
post_migrate_check:
  enabled: true
  extra_objects: all            # every stray object, graded `warning`
  escalate: [extra_object]      # ...and a deploy that finds one stops
```

`extra_objects: all` passes `--extra-objects all` to the live-drift check
(confiture 1.30.0). It is **off by default** (`declared`): turning it on can
fail a deploy on an object nobody ever put in the tree, a role-owned policy or
an extension a DBA installed. `extra_object` is a valid `escalate` kind only
together with it, because at the default the item is `info` and escalation
promotes warnings; a config that names it without the opt-in is a validation
error rather than a gate that cannot fire. Without `escalate` the items are
reported as warnings and the deploy passes (a stray policy aside, which fails it
either way).

##### Redefined views and objects (`view_definition_mismatch`, `object_definition_mismatch`)

confiture 1.36.0 adds two `warning` kinds:

- `object_definition_mismatch`: a domain, composite or range type, policy or rule
  the database defines otherwise than the tree (confiture#708). A changed role,
  `NOT NULL` or base type is reported on every gate. A changed expression (a
  `CHECK`, a `DEFAULT`, a policy's `USING`) is reported only on a scratch server.
- `view_definition_mismatch`: a view or materialized view whose query the
  database holds otherwise (confiture#719). It is reported **only** on a scratch
  server.

⚠️ From confiture 1.50.0 a redefined **policy** is `critical`, not a warning, and
fails the gate on its own; a redefined domain, type or rule is still a warning,
which is what `escalate: [object_definition_mismatch]` now promotes. Without a
scratch server, confiture compares a policy's `USING` and `WITH CHECK` by asking
the live server to plan both (`EXPLAIN`, read-only, nothing executed), so
`USING (true)` in place of a tenant check, which 1.49.0 did not report at all,
now stops the deploy.

That planning needs the **drift role**, the role in the environment YAML's
`database_url`, to have `SELECT` on each table with a policy whose expression
the tree spells differently from PostgreSQL's own rendering of it (for example
`IN (1, 2)`, stored as `= ANY (ARRAY[...])`). Without it the policy cannot be
compared and confiture grades it `critical`, failing closed:

```
CRITICAL object_definition_mismatch public.tb_post.p_post: Policy
'public.tb_post.p_post' expressions could not be compared on this server
(permission denied for table tb_post), so the policy is not shown to match the
tree and is reported critical. Grant the drift role SELECT on the table ...
```

The migration role usually owns its tables and is not affected. A gate run as a
separate read-only role is: grant it `SELECT` on those tables, or set
`scratch_url` so the comparison happens on a scratch server.

The scratch server is the environment YAML's `scratch_url`: a writable server
where confiture creates a throwaway database, builds the tree and reads it back.
It is never the target database. fraisier passes no `--scratch-url`, so this key
alone decides it:

```yaml
# db/environments/production.yaml
database_url: postgresql://app@db/app
scratch_url: postgresql://app@db/postgres
```

Without `scratch_url`, `escalate: [view_definition_mismatch]` could never fire, so
the gate refuses to run rather than pass a redefined view. With `on_critical:
fail`, that fails the deploy.

⚠️ A `scratch_url` changes more than the new kind. A materialized view whose query
drifted *and* that lost a unique index fails the gate from 1.36.0 (confiture#701).
On 1.35.0 a scratch server hid that loss; without one it already failed.
And a tree that declares TVIEWs needs a scratch server with pg_tviews
installed, the release the target database runs. From confiture 1.36.1 (the
floor fraisier pins) confiture creates the extension in the scratch database
itself, and a scratch server without pg_tviews is refused with `CONFIG_014`,
exit 5, so the gate cannot run. Up to 1.36.0 such a tree was built with each
TVIEW as a plain table, and the gate failed on a false `missing_table`
(confiture#730).

##### Row-level security and routine security (confiture 1.50.0)

Two kinds are new in confiture 1.50.0, and both are `critical`, so neither needs
nor accepts `escalate`:

- `row_security_mismatch`: a table whose `ENABLE` / `FORCE ROW LEVEL SECURITY`
  differs from the tree's. A table with row-level security switched off makes
  every policy on it inert; up to 1.49.0 the gate passed it.
- `routine_security_mismatch`: a routine that runs `SECURITY DEFINER` where the
  tree says `SECURITY INVOKER` (or the reverse), or whose pinned `search_path`
  was dropped or added. A changed body alone is still no finding.

⚠️ A database that drifted this way before the upgrade fails its next deploy with
`on_critical: fail`. Bring the database back to the tree (or the tree to the
database) rather than disabling the gate.

### TVIEWs after a restore or a failover (#422)

A [pg_tviews](https://github.com/fraiseql/pg_tviews) TVIEW is a table kept in step
with a backing view. An **UNLOGGED** one is emptied by a crash-recovery start, a
failover and a physical restore, and nothing then tells the application: every
count passes, the schema is unchanged, and the read model is gone. confiture's
drift check is schema-only, so it cannot see this.

What fraisier does about it:

| When | What | Failing means |
|---|---|---|
| after a `pg_restore` (`db restore`, `restore_migrate`) | calls `pg_tviews_rebuild_all(only_empty => true)` on the restored database; the result is logged as `pg_tviews: rebuilt N reset TVIEW(s)` and carried on `RestoreResult.tviews_rebuilt` (`None` = the database has no pg_tviews) | the restore fails with `stage="tview_rebuild"`, before the service starts |
| after the migration, in every deploy | reads each TVIEW and its backing view from `tviews.registry` and refuses one that is empty while its view has rows | the deploy stops, naming each `tv_*`/`v_*` pair |
| before the service starts in `restore_migrate` | the same probe | the restore stops with the service still down |

**The role that rebuilds** is `admin_url`'s (#460). From pg_tviews 0.1.0-beta.27,
`pg_tviews_rebuild_all` is no longer executable by `PUBLIC`. So unless that role is a
superuser or the extension's owner, it needs:

```sql
GRANT EXECUTE ON FUNCTION tviews.pg_tviews_rebuild_all(boolean) TO <admin_url role>;
```

That is all it needs: pg_tviews rebuilds, reads and counts each TVIEW as its owner, so
the role needs no privilege on the TVIEWs themselves (measured on beta.27). For the same
reason a refusal past that grant is the owner's (it lost `SELECT` on a table its TVIEW
reads, say), and a superuser gets it too.

- **pgBackRest restore.** The restore is physical, so the grant comes back with the
  backup: make it on the source. While the cluster is still up, fraisier asks
  `has_function_privilege` as that role and refuses before anything is stopped, naming
  the `GRANT`. A cluster that is already down cannot be asked; the rebuild itself then
  fails closed with the same `GRANT` in its message.
- **pg_dump restore.** `CREATE EXTENSION pg_tviews` needs a superuser (it creates a base
  type), so a dump restore of a pg_tviews database already runs as one and needs no
  grant. A grant made in the target database would not survive it anyway: the restore
  drops and recreates the database.
- **`fraisier db tviews rebuild`, and a rebuild that fails in either restore.** A
  `42501` names the missing `GRANT`. If the function was allowed, the refusal is the
  TVIEW owner's, and it says so instead.

A TVIEW the deploy role may not read, or whose backing view it may not read, cannot be
verified. The probe logs `pg_tviews: cannot verify …` naming it and the `GRANT` that
fixes it, skips it, and does not fail the deploy; the TVIEWs the role can read are still
checked. Which `GRANT` depends on the pg_tviews:

- **0.1.0-beta.25 to beta.34** (read contract 2): the backing view takes its TVIEW
  table's `SELECT` grants, so the fix is `GRANT SELECT ON <schema>.tv_<entity> TO
  <current role>`.
- **0.1.0-beta.35 and later** (read contract 3): the backing view is its TVIEW owner's
  alone. No grant reaches it, so a deploy role that reads `tv_<entity>` is refused all
  the same, and the fix is `GRANT <TVIEW owner> TO <current role>`. A deploy role that
  owns its TVIEWs needs nothing.

Under `on_empty: fail` that is not a warning: a TVIEW nobody can look at has cleared
nothing, so a gate the project declared (and the restore probe) stops, naming each one and
the `GRANT` that fixes it. `on_empty: warn`, and a gate that is only the default, keep
the log line.

pg_tviews 0.1.0-beta.35 also reports empty TVIEWs itself, in
`pg_tviews_check_health()`'s `contents` component. fraisier does not read it: it leaves
out UNLOGGED TVIEWs, and a TVIEW whose owner the caller is not a member of, and answers
`OK` all the same (measured), where the probe names each TVIEW it could not check.

`on_empty: warn` turns the refusals into a log line, the way `on_critical: warn`
does; `fail` is the default for the same reason it is there. The probe follows
`enabled`: declining the gate declines it. A database without pg_tviews is never
asked. A probe that *could not run* fails a gate you declared and only warns for
the default one, exactly as the drift gate does.

A pg_dump restore does not empty a TVIEW (the dump carries UNLOGGED data). What it
does with pg_tviews' validity table depends on the version:

- **beta.27 and beta.28** leave the validity table out of the dump. Every UNLOGGED
  TVIEW restores as *reset*, and the rebuild refills each one from its backing view.
  On a dump restore that costs one full pass over those backing views, not one query
  (measured on beta.27 and beta.28). A LOGGED TVIEW, the default from beta.28, has
  no validity row to lose and is left alone.
- **From beta.29** the validity table travels with the rows, so a plain dump
  restore comes back trusted and the rebuild normally finds nothing to do.

On a physical restore, on every version, the rebuild is what puts the rows back.

**After a failover or a crash restart** fraisier is not in the loop, so the step is
yours. Promote, then, on the new primary:

```bash
fraisier db tviews status api -e production     # what is empty? exits 1 if any
fraisier db tviews rebuild api -e production    # fill the ones PostgreSQL reset
fraisier db tviews rebuild api -e production --all   # a LOGGED one, or a stale one
```

From pg_tviews 0.1.0-beta.27, `rebuild` without `--all` fills only the TVIEWs
**PostgreSQL reset**: UNLOGGED ones that a crash, failover or restore emptied. A TVIEW
that is merely empty (truncated by hand, say) is not a reset one, so only `--all`
refills it. `status` and the deploy gate's refusal both say so.

Read contract 2 (pg_tviews 0.1.0-beta.30, the first release to offer it) changes two
more things here (#461):

- A TVIEW is **LOGGED** unless it is declared `logged: false`, so a failover, a crash
  restart or a physical restore keeps it.
- After a crash restart or a promotion, pg_tviews itself refills the reset TVIEWs in
  every database (`pg_tviews.auto_rebuild_databases = '*'`, its default).

`status` reads `pg_tviews_profile()`, which is read-only and works on a standby.
An UNLOGGED TVIEW cannot be *read* on a standby, so there the emptiness check is
reported as unavailable rather than guessed. `rebuild` refuses on a standby —
pg_tviews does — and says so. Both take the per-fraise deployment lock;
`--skip-if-locked` makes a held lock a non-event for a timer.

Exit codes of `status`: `0` nothing is empty, `1` a TVIEW is empty under a
populated view, `3` it could not check (no pg_tviews, an older one, no
connection). A host that could not look never reports what a host that looked and
passed reports.

**pg_tviews must be 0.1.0-beta.30 or later.** fraisier and confiture read its read
contracts 2 and 3, and fraisier is tested on 0.1.0-beta.38. On an older pg_tviews
confiture refuses with `CONFIG_014`, so on such a host the drift gate fails every
deploy of a TVIEW project, after its migrations ran. So does the migration preflight,
and `migrate up` refuses a migration that creates or drops a TVIEW before applying
anything. fraisier's own TVIEW checks refuse it too, and say how to recreate it.
`fraisier doctor` checks this beforehand (`pg_tviews_contract`) by asking confiture's
own `require_supported_pg_tviews_on`, since `pg_extension.extversion` reads `0.1.0` on
every beta.

#### Upgrading pg_tviews

From 0.1.0-beta.38, pg_tviews runs on PostgreSQL 18 only: `CREATE EXTENSION` refuses
16 and 17. A server on 16 or 17 moves to PostgreSQL 18 first, on the pg_tviews
release it runs now, and only then takes the new package.

An upgrade is three steps: install the new package (with jsonb_delta, which pg_tviews
requires), restart PostgreSQL so it loads the new library, then bring each database's
pg_tviews catalog to that library. A release updates only from the one before it, so
what the third step is depends on the release the database is on:

- **From the release before** (0.1.0-beta.37 to beta.38): the next deploy does it.
  Its `migrate up` runs `ALTER EXTENSION pg_tviews UPDATE` under the migration lock,
  before applying any migration, and the deploy logs a warning saying so:
  `pg_tviews 0.1.0-beta.37 updated to 0.1.0-beta.38: migrate up ran ALTER EXTENSION
  pg_tviews UPDATE before applying migrations, which re-derived every TVIEW`.
- **From any older release** (0.1.0-beta.36 and earlier, to beta.38): no update
  reaches it, so the extension is dropped and every TVIEW created again. fraisier
  never does that itself. A deploy refuses before applying anything and names the
  command to run by hand, from the project directory:

  ```bash
  confiture migrate up --recreate-pg-tviews --config db/environments/<env>.yaml
  ```

  In one transaction it drops the extension, creates it again and creates every TVIEW
  the schema files declare; base tables keep their rows, each TVIEW is refilled from
  them, and the pending migrations are applied too. Then deploy again. Until it runs,
  pg_tviews refuses every write to a TVIEW's base tables (`55000`), so run it right
  after the restart.

A deploy that cannot bring the catalog to the library fails with
`PG_TVIEWS_NOT_UPDATED`, changes nothing, and says which release the database is
still on. Besides the recreate above, that happens when:

- **The update re-derives a TVIEW whose owner may no longer read what it reads.**
  PostgreSQL refuses the whole update (`42501`), naming the first such TVIEW, its
  owner and the privilege. Grant it, or drop that TVIEW, then deploy again.
- **PostgreSQL was not restarted** after the package was installed: the library
  loaded is not the one installed. Restart it.

With `pre_migrate_verify: true` the update runs before the verification, under the
same migration lock: the verification is a dry run, and a dry run updates nothing,
so it would otherwise refuse every deploy between the restart and the update. A
refused update stops the deploy there, as above, before anything is verified or
applied.

pg_tviews 0.1.0-beta.36 and later also refuse three kinds of TVIEW migrations that
older releases took. A deploy that hits one fails like any failed migration, and its
message says what to do:

- **`42P13`**: a function the TVIEW calls sets a `search_path` that does not end in
  `pg_temp`. PostgreSQL's hint gives the fix:
  `ALTER FUNCTION <function> SET search_path = <schema>, pg_temp`.
- **`42710`**: the TVIEW's GraphQL type name is another TVIEW's. Name its type with
  the `typename` option, or rename the other one's.
- **`42501`** on a table of another role: a TVIEW whose definition reads it needs
  `TRIGGER` on it, because pg_tviews refreshes the TVIEW through triggers there. The
  deploy names the `GRANT TRIGGER ON <table> TO <role>` to run as that table's owner.

### Leaving TVIEW rows out of a dump: `tview_data` (#471)

A TVIEW's rows can be rebuilt from its backing view, so a dump does not have to
carry them. `tview_data: exclude` leaves them out of `fraisier backup run` (top-level
`backup:` block) and of the pre-migration dump gate (`database.pre_migrate_dump`):

```yaml
backup:
  tview_data: exclude          # keep (default) | exclude
fraises:
  api:
    environments:
      production:
        database:
          pre_migrate_dump:
            enabled: true
            output_dir: /var/lib/postgresql/pre_migrate
            tview_data: exclude
```

**What it trades.** The dump is smaller and faster to write: about half the size
on a small read model (measured on beta.27 and beta.29). That matters most for the
gate, which runs inside every migrating deploy. The restore pays for it: every
TVIEW is refilled from its view. On pg_tviews beta.27 and beta.28 a dump restore
refills every UNLOGGED TVIEW anyway, so for those the lean dump costs nothing. A
LOGGED one (the default from beta.28), and from beta.29 any TVIEW, restores from a
full dump with nothing to refill, so there the refill is the real cost of the
smaller dump.

- **The TVIEWs come from pg_tviews' registry** of the database `pg_dump` dumps,
  never from a `tv_*` name: a plain table may carry that name. Each is passed to
  `pg_dump --exclude-table-data` quoted. The tables are still created.
- **The dump is checked.** `--exclude-table-data` that matches nothing gives a
  full dump without a word, so the archive's table of contents must show every
  TVIEW without its rows, or the backup fails.
- **No pg_tviews in the database:** logged, and the dump is a plain full one. **A
  pg_tviews fraisier cannot read**, or no connection to read it: the backup
  fails and the gate aborts the deploy before migrating. Dumping everything
  instead would quietly ignore the setting. That includes a pg_tviews older
  than beta.30, which offers only read contract 1; the message says how to
  create it again at the current release.
- **Lean dumps are a size series of their own.** They are named
  `{db}_{mode}_{timestamp}_lean[_{algo}].dump`. The size check (a dump under half
  of the previous one fails) compares a lean dump only with lean ones, and a full
  dump only with full ones. Retention does not separate them: `keep_last`, the
  gate's newest-dump floor and a `retain` `match` count lean and full dumps
  together, so the newest kept dump may be a lean one.
- **fraisier's restore refills them explicitly.** When the archive creates a
  registered TVIEW without its rows (or, if the archive could not be read, when
  the file is named `_lean`), the restore runs
  `pg_tviews_rebuild_all(only_empty => false)` instead of `only_empty`, and logs
  `pg_tviews: refilled N TVIEW(s) left out of a lean dump`. `only_empty` would
  miss them: it never refills a LOGGED TVIEW (the default from beta.28), and from
  beta.29 an excluded UNLOGGED one keeps its validity row. beta.32's refill on the
  first write does not replace it: a read before any write would see none.
- ⚠️ **A lean dump restored outside fraisier** (a plain `pg_restore`) leaves every
  TVIEW empty, and `fraisier db tviews rebuild` without `--all` will not fill
  them. From pg_tviews beta.32 the first write that reaches an empty TVIEW
  refills it, but nothing does before that write: an application that reads
  first reads no rows (measured on beta.32, and the same on beta.30, where the
  write does not refill it either). Run `fraisier db tviews rebuild FRAISE -e ENV --all`, or
  `SELECT * FROM tviews.pg_tviews_rebuild_all(only_empty => false)`, before the
  application reads them. This is why the default is `keep`.

### `database.post_migrate`: SQL hooks after migrate

A list of steps; each step runs exactly one of `sql_dir` (every `.sql`
file in the directory, sorted) or `sql_file` (a single file) against the
fraise's `database_url`. Both modes are designed to be idempotent so a
re-deploy after a partial failure is safe.

```yaml
database:
  database_url: !envvar DATABASE_URL
  strategy: apply
  post_migrate:
    - sql_dir: db/7_grant/   # idempotent grant sweep — see below
      on_error: halt          # default: abort before restart
    - sql_file: db/post_migrate.sql
      on_error: warn          # log and continue
```

**Failure policy**:

- `halt` (default) — raises `DeploymentError` and aborts the deploy *before*
  the service is restarted. The new code never serves traffic, so no
  rollback is needed: the old service keeps running on the old commit.
- `warn` — logs the failure and continues. Use sparingly; this is
  appropriate for housekeeping (e.g. refresh a stale materialized view)
  but never for grants the app is about to require.

The canonical use case is **grant reconciliation**: when a confiture
migration creates a new relation, the app role's grants aren't
automatically extended. A small idempotent SQL file under `db/7_grant/`
keeps the app role's privileges in sync with whatever the migration
introduced.

### `smoke_tests`: authenticated probes after restart

A list of HTTP probes that run against the freshly-deployed service,
authenticated either via a static `!envvar` header or via a
`token_provider` block (see [Token providers for authenticated smoke
tests](#token-providers-for-authenticated-smoke-tests) earlier in this
guide for the provider catalog).

**Failure policy** — `on_failure:` on each probe:

- `rollback` (default) — invoke `ApiDeployer.rollback()`, which checks
  out the previous SHA, reverses migrations if reversible, and restarts
  the service. The deploy returns `status=rolled_back`.
- `halt` — leave the broken-but-unhealthy revision live. The deploy
  returns `status=failed`. Use when rollback would itself cause data
  loss (e.g. an irreversible migration just ran) — the operator
  investigates while the broken code keeps serving.
- `warn` — log the failure and let the deploy succeed. Use only for
  flaky probes whose failures are tolerable.

A token-provider failure (script crash, IdP 401, network error) is
distinct from a smoke-test failure: it raises `DeploymentError` and
**halts without rolling back**, since a transient IdP hiccup is not a
code regression.

### Worked example: post-migrate grants + authenticated smoke

The combined shape — verbatim from `fraises.example.yaml`:

```yaml
environments:
  production:
    database:
      database_url: !envvar DATABASE_URL
      strategy: apply
      backup_before_deploy: true
      pre_migrate_dump:          # enforced gate: dump+verify BEFORE migrating,
        enabled: true            # abort the deploy if the dump fails
        output_dir: /var/backups/myapp/pre_migrate
        min_free_gb: 20
        retention_hours: 168
      post_migrate:
        - sql_dir: db/7_grant/
          on_error: halt
    health_check:
      url: https://api.myapp.io/health
      timeout: 30
    smoke_tests:
      - name: authenticated_me
        method: POST
        url: /graphql
        headers:
          Authorization: !envvar SMOKE_TEST_JWT
        body: '{"query":"{ me { id role } }"}'
        on_failure: rollback
        assert:
          - { json_path: $.data.me.id, not_null: true }
          - { json_path: $.data.me.role, equals: admin }
          - { json_path: $.errors, null: true }
```

This wires the full chain: migrate → post_migrate grants → restart →
`/health` poll → authenticated GraphQL probe. Any step's failure
triggers its declared policy.

---

## Multi-Environment Setup

A typical setup has staging and production on separate servers. In `fraises.yaml`, assign
each environment a server:

```yaml
environments:
  staging:
    server: staging.myserver.com
  production:
    server: prod.myserver.com
```

Then on each server, run scaffold and setup:

```bash
# On staging.myserver.com
fraisier scaffold
sudo fraisier scaffold-install --yes
sudo fraisier setup

# On prod.myserver.com
fraisier scaffold
sudo fraisier scaffold-install --yes
sudo fraisier setup
```

`--server` is optional and narrows the render to one logical server. It is
not needed for correctness: the generated tree is valid for every machine,
because the webhook unit is addressed by host in its filename and the
installer picks this machine's.

Naming an unknown server is an error, not a narrower render. A typo'd
`--server` used to produce a unit with the fraisier state directories and no
application paths — installable, and then broken on every deploy.

### How the webhook unit reaches the right host

The webhook service runs `ProtectSystem=strict`: the entire filesystem is
read-only inside its sandbox except the paths listed in `ReadWritePaths=`.
Every bare repo and application directory a host deploys must appear there,
or `git fetch` fails with `Read-only file system` (exit 255) even though the
same path is writable from a login shell.

The rule, in one line:

> When any environment declares a `server:`, the scaffold tree contains
> **only** `fraisier-{project}-webhook-{slug}.service` files — one per logical
> server — and `install.sh` copies the one matching `hostname -s` to
> `/etc/systemd/system/fraisier-{project}-webhook.service`. When no
> environment declares a `server:`, the tree contains the single unslugged
> file.

Consequences worth knowing:

- **The installed unit's name never changes.** Only the source filename in
  the scaffold tree carries the host. Nothing is renamed, enabled or disabled
  on the machine.
- **There is no fallback.** A leftover `fraisier-{project}-webhook.service`
  in a multi-server tree is never installed, and a machine whose slugged unit
  is missing is a hard error rather than a skipped step.
- **Every environment must declare a `server:`** once any of them does. An
  environment with no server belongs to no machine, so its trees reach no
  unit's allowlist; the render refuses rather than dropping it silently.

To check a host before installing:

```bash
fraisier doctor --check webhook_hosted_trees_writable   # reads the installed unit
sudo fraisier doctor --probe-sandbox                    # actually writes, under strict
```

The `--server` filter (when you do use it) ensures that:
- Systemd units are only generated for environments assigned to that server
- The webhook service's `ReadWritePaths` only includes that server's paths
- Sudoers entries only reference local service names

### Carrying a custom webhook unit

If you maintain your own `fraisier-{project}-webhook.service` — a drop-in
under `/etc/systemd/system/fraisier-{project}-webhook.service.d/`, or a
hand-edited unit — you own the `ReadWritePaths=` list, and no template fix
reaches it. Keep every `git_repo` and `app_path` of every environment that
host deploys in the list, plus any `database.pre_migrate_dump.output_dir`.
`fraisier doctor` reads the *installed* unit precisely so it can still tell
you when one is missing.

Operators who added a `prod-paths.conf` drop-in as a workaround for a webhook
unit carrying the wrong host's paths can remove it after upgrading and
re-running `fraisier scaffold && sudo fraisier scaffold-install --yes`.
Leaving it in place is harmless — a drop-in's `ReadWritePaths=` adds to the
unit's list rather than replacing it.

### Branch mapping for multiple environments

```yaml
branch_mapping:
  main:
    fraise: my_api
    environment: production
  staging:
    fraise: my_api
    environment: staging
```

Pushing to `main` triggers a production deployment; pushing to `staging` triggers a staging
deployment.

---

## Security Model

### Two-user model

Fraisier separates deployment and application concerns into two system users:

| User | Purpose | Has access to |
|---|---|---|
| `deploy_user` (e.g. `fraisier`) | Runs fraisier, the webhook, git operations | `app_path` (write), systemctl wrapper |
| `service.user` / `install.user` (e.g. `myapp`) | Runs the application process and install command | `app_path` (read/exec), database |

The deploy user never runs the application. The application user never touches deployment
infrastructure.

When `install.user` differs from `deploy_user`, fraisier runs `chown -R <install.user>
<app_path>/.venv` before the install step. This prevents permission errors that occur when the
`.venv` directory (gitignored, so not recreated by checkout) was previously owned by the deploy
user.

### Who may trigger a deploy: the deploy socket

Each fraise environment has a deploy socket,
`/run/fraisier/<fraise>-<environment>/deploy.sock`, and whoever can connect to
it can start a deploy. By default that is the deploy user alone: the socket is
`deploy_user`'s with mode `0600`, and `deploy-daemon` also checks the
connecting process (`SO_PEERCRED`) and refuses any uid other than the deploy
user's or root's. The webhook, `deploy-checker` and `fraisier deploy` all run
as the deploy user, so nothing else is needed.

If another program must trigger deploys itself (a web application running as
`www-data`, for instance), name its group explicitly:

```yaml
scaffold:
  deploy_socket_allowed_group: www-data
```

The socket then belongs to that group with mode `0660`, and the daemon also
accepts processes whose group id is that group or whose user is a member of
it. Every member of the group can deploy: choose a group that holds only the
programs that should. Re-run `fraisier scaffold` and `scaffold-install` after
changing it.

`scaffold.socket_user` and `scaffold.socket_group` are refused: they never took
effect (the socket was always `www-data`'s), and the opt-in above replaces them.

### Service restart wrapper

Fraisier generates one restricted wrapper script and installs it via sudoers:

**`systemctl-wrapper.sh`** — `deploy_user` can only restart the specific services listed in
`fraises.yaml`. It cannot stop, start, or touch any other service.

It is referenced via an environment variable:

```bash
FRAISIER_SYSTEMCTL_WRAPPER=/path/to/systemctl-wrapper.sh
```

### PostgreSQL admin operations

Strategies that perform privileged DB operations (`rebuild`, `restore_migrate`) require a
superuser `admin_url` in the environment's `database.admin_url` field. No sudo or wrapper
script is involved — `dbops` connects directly via libpq.

The recommended form is peer-auth over the Unix socket:

```yaml
database:
  admin_url: "postgresql:///postgres?host=/var/run/postgresql"
```

Check that the systemctl wrapper is in place before deploying:

```bash
fraisier validate-deployment my_api production
```

Or test it directly:

```bash
fraisier test-wrapper my_api production systemctl restart
```

### Webhook security

- HMAC signature verification (GitHub, Gitea, Bitbucket) or token comparison (GitLab)
- Requires `FRAISIER_WEBHOOK_SECRET` (minimum 32 characters)
- Rate-limited to 10 requests/minute per IP
- Webhook requests that fail signature verification are rejected with 403

---

## Webhook Setup

### 1. Start the webhook server

The scaffold generates a systemd unit (`fraisier-<project>-webhook.service`). Enable it:

```bash
sudo systemctl enable fraisier-myapp-webhook.service
sudo systemctl start fraisier-myapp-webhook.service
```

The webhook server listens on port 8080 by default. Configure via environment variables:

```bash
FRAISIER_WEBHOOK_SECRET=...
FRAISIER_PORT=8080              # default
FRAISIER_HOST=0.0.0.0           # default
FRAISIER_GIT_PROVIDER=github    # github, gitlab, gitea, or bitbucket
```

### 2. Configure the webhook in your git provider

**GitHub**: Repository → Settings → Webhooks → Add webhook
- Payload URL: `https://deploy.mycompany.com/webhook`
- Content type: `application/json`
- Secret: value of `FRAISIER_WEBHOOK_SECRET`
- Events: Just the push event

**GitLab**: Repository → Settings → Webhooks
- URL: `https://deploy.mycompany.com/webhook`
- Secret token: value of `FRAISIER_WEBHOOK_SECRET`
- Trigger: Push events

**Gitea** / **Bitbucket**: Similar — set target URL and secret.

### 3. Verify webhook delivery

```bash
fraisier webhooks --limit 10
```

---

## Operational Procedures

### Checking deployment status

```bash
# Single fraise
fraisier status my_api production

# All fraises in a table
fraisier status-all

# Last deployment from the status file
fraisier deploy-status

# Deployment history
fraisier history --fraise my_api --environment production --limit 20

# Statistics
fraisier stats --fraise my_api --days 7
```

### Manual rollback

```bash
# Roll back to the last known good SHA
fraisier rollback my_api production

# Roll back to a specific commit
fraisier rollback my_api production --to-version abc1234
```

Rollback runs the reverse migration steps, checks out the old code, and restarts the service.

### Viewing logs

```bash
# Webhook server logs
sudo journalctl -u fraisier-myapp-webhook.service -f

# Application logs
sudo journalctl -u my-api.service -f

# Deployment activity (fraisier's own output)
sudo journalctl -u fraisier-myapp-webhook.service --since "1 hour ago"
```

### Checking health

```bash
# All services
fraisier health

# Production only
fraisier health --env production

# Wait until healthy (useful in scripts)
fraisier health --env production --wait
```

### Pre-deployment validation

Before deploying to production, check readiness:

```bash
fraisier validate-deployment my_api production
```

Checks performed:
- Configuration is valid
- Bare repository is reachable
- Required environment variables are set
- Wrapper scripts exist and are executable
- Systemd service is known to systemd
- Database credentials are valid (if database configured)

### Conditional deployment

Deploy only if the remote has new commits:

```bash
fraisier deploy my_api production --if-changed
```

Useful in cron jobs or CI pipelines where you want to avoid no-op deployments.

### Pruning the pre-migrate dump corpus without a deploy (#420)

`pre_migrate_dump.retention_hours` and `keep_last` used to be applied only inside
a deploy, after a successful dump. A quiet week — a freeze, a holiday — therefore
left the whole corpus on disk, and on a host where the dump directory shares a
partition with PGDATA that is exactly when it is largest.

`fraisier backup prune --pre-migrate FRAISE -e ENV` applies the same rules, with
the same call the gate makes, whenever you run it. `scaffold` also renders a
timer for each fraise and environment whose gate is enabled **and** has a rule:

```yaml
pre_migrate_dump:
  enabled: true
  output_dir: /var/lib/postgresql/pre_migrate
  retention_hours: 72          # an integer >= 1
  keep_last: 10                # optional; either rule alone is a complete policy
  prune_schedule: daily        # optional; systemd OnCalendar text, default daily
```

- **The newest dump is never pruned**, and that is not configuration. It is the
  rollback point for the next migration, so a timer cannot empty the corpus —
  an all-expired directory keeps its newest dump and the command warns that only
  the floor is holding it open.
- **It takes the per-fraise deployment lock** and skips (exit 0) when a deploy
  holds it, because a gate may be mid-dump. `--dry-run` takes no lock and deletes
  nothing.
- **A gate with no rule renders no timer**, and the command called by hand exits 1
  rather than 0: a prune that was asked for and did nothing must not report
  success. A disabled gate has nothing to do and exits 0.
- It runs as `scaffold.deploy_user`, the account whose deploys write the dumps.
  The unit grants `ReadWritePaths=` to the directory and the lock directory, and
  nothing above them.
- The timer exists on a host only after `fraisier scaffold && sudo fraisier
  scaffold-install --yes`; `fraisier doctor` (`backup_retention`) says so until it
  does.

### Retention for a corpus you receive

A host that is rsync'd backups from somewhere else has no fraise producing
them, so nothing on that host knows the corpus exists — and nothing prunes
it. Declare the policy under `backup.environments.<env>.retain`, keyed by the
**receiving** environment:

```yaml
backup:
  environments:
    development:                    # the host that receives the corpus
      retain:
        - dir: /backup/production
          match: "*_full_*.dump"    # default "*.dump"
          retention_days: 3
          keep_minimum: 3           # default 3
          schedule: "*-*-* 05:30:00 UTC"
          name: production-full     # default: the dir basename
          user: fraisier            # default: scaffold.deploy_user
          min_free_gb: 20           # default: none — no threshold
```

Each entry renders a `.service` and `.timer` pair that `scaffold-install`
installs **and enables**. `fraisier scaffold-diff` reports a missing one and
`fraisier doctor` reports a corpus nothing is pruning — which is the part
that was missing when a destination host filled its disk: the unit meant to
prune it was hand-written in the consuming repo and checked by nobody.

Run it by hand on the destination:

```bash
fraisier backup prune --env development
fraisier backup prune --env development --name production-full --dry-run
fraisier backup prune --env development --json
```

**Deletion runs on the destination, and only there.** Nothing gives the
producing side a way to expire this host's copies, and no `rsync --delete*`
flag appears anywhere fraisier renders: a compromised sender key cannot erase
the corpus it pushed.

#### `keep_minimum` and the stalled-producer warning

`keep_minimum` exempts the newest N dumps from the age rule *entirely*,
before the cutoff is applied. Without it, a producer that stops producing
ages its whole corpus out in one run — every dump is past the window on the
same night, and the destination is left with nothing.

When the floor is the only reason anything survived, the prune says so:

```
WARNING: every backup in /backup/production is past its retention window;
only keep_minimum=3 is holding the corpus open. The newest is 96h old
(prod_full_20260804.dump). Nothing recent has arrived — check the producer.
```

It exits 0 deliberately. A non-zero here would put the timer in `failed` and
stop the pruning that is still working, on top of a producer that is already
broken.

#### The floor protects the newest *valid* dumps

`keep_minimum` counted and did not validate, so a partially transferred dump —
the newest thing in the directory by mtime — was the first thing the floor
protected, and with a stalled producer it held that slot while every good dump
aged out around it.

A dump that contests a floor slot is now checked with `pg_restore --list`. One
that fails does not hold a slot, so the next readable dump is protected in its
place, and the prune names it:

```
WARNING: 1 backup(s) in /backup/production are not readable archives and were
not allowed to hold a keep_minimum slot: prod_full_20260808.dump. A dump
pg_restore cannot list cannot be restored from — check the transfer.
```

The limit is exact. **No readable dump is removed that the old floor would have
kept**, and anything newly removed is both unreadable *and* already past the
retention window. An unreadable dump inside the window is still kept.

Verification is bounded to the dumps that actually contest a slot: nothing is
checked when `keep_minimum` is 0, when nothing is past the cutoff, or once the
floor is full. A nightly sweep of a whole corpus would shell out once per file.
`fraisier doctor` is the thorough check.

On a host with no PostgreSQL client tools every dump is *unverifiable*, which is
not the same as invalid: those spend floor slots exactly as before, so a missing
`pg_restore` never becomes a retention change.

#### `min_free_gb` — a policy is not a disk alarm

Retention bounds the corpus in the steady state, and that is not the same as
watching the disk:

- the policy can be correct and the volume still fill, because something else
  on it grew;
- `keep_minimum` deliberately refuses to delete below its floor, so a stalled
  producer plus a full disk is a state retention will not resolve.

`min_free_gb` sits on the entry rather than under `backup:` because a threshold
is a property of a volume, and two corpora on different disks need different
numbers. It is optional, and **absent means no threshold** — which every config
written before it is, so nothing new fails on upgrade.

With one declared, `fraisier doctor` fails when the volume is below it and
`backup prune` warns:

```
WARNING: /backup/production has 5.2GB free, below the min_free_gb=20 declared
for production-full. Retention bounds this corpus but cannot recover a disk
something else filled.
```

The prune still prunes and still exits 0, for the same reason the
stalled-producer warning does.

A volume whose free space cannot be read is reported as unknown, never as
"there is room" — the same rule `db restore` applies to a lock it cannot
evaluate.

### Scheduled timers you switch on

`scaffold-install` copies three more timer pairs to every host and starts none
of them. Each one does something with a real cost, so each is opt-in:

```yaml
scaffold:
  systemd:
    timers:
      backup: false           # all three default to false
      deploy_checker: false
      restore_staging: false
```

| family | schedule | what turning it on starts |
|---|---|---|
| `backup` | daily 03:00 (±5 min) | `pg_dump \| gzip` of every local database into `/var/backups/{project}` |
| `deploy_checker` | every `health.deploy_poll_interval_seconds` (default 60) | polls each fraise and environment, deploying the ones whose branch has moved |
| `restore_staging` | daily 02:00 | restores each `restore_migrate` staging database from the production backup, **overwriting it** |

Set one to `true` and re-run `fraisier scaffold && sudo fraisier
scaffold-install --yes`; the installer enables it after the units are on disk
and systemd has re-read them.

`install.sh` lists the ones it left alone at the end of every run, and
`fraisier doctor`'s `inert_timers` check reports the same. Both are always
informational — every family off is a configured state, not a fault.

`backup`'s retention is **not** the `retain:` policy above. `backup.sh` carries
its own 30-day window with a floor of 3 per database; `retain:` describes a
corpus this host *receives*, which `backup` does not produce. A host can want
both, and they do not interact.

> `restore_staging`'s units render only where a fraise declares
> `database.strategy: restore_migrate` on a staging-named environment. The knob
> does nothing without that.

### What a restore checks before it destroys anything

`db restore` and the `restore_migrate` strategy drop and recreate the target
database. Before that happens, the dump it is about to restore is read with
`pg_restore --list`; a dump that fails is refused **before** the service is
stopped and before the database is dropped.

This matters because the two steps that look like validation are not.
`find_latest_backup` sorts by mtime and the age check compares mtime to a
cutoff — neither opens the file. Until this check existed, the first honest read
of the archive happened three steps *after* the database was gone, so an
unreadable dump cost the staging database it was meant to replace.

`--skip-preflight` does not skip it, and neither does
`database.preflight.enabled: false`. An emergency restore may reasonably skip
*migration* validation; it may not skip "is this a file `pg_restore` can read",
because that is the check standing between a corrupt dump and a live database.

On a host without PostgreSQL client tools the check reports that it could not
run and the restore proceeds, so no host loses the ability to restore.

#### `min_tables` is bookkeeping, not the guard

`database.restore.min_tables` is an optional floor on the table count after
migrations. It defaults to `0`, meaning **no floor**, and a restore with no floor
says so rather than leaving the absence to be assumed:

```
Restore complete: 4 migration(s) applied
  Note: no table-count floor configured (database.restore.min_tables); the
  restored database was not checked for emptiness.
```

Set it if you know roughly how many tables the database should have. But do not
mistake it for protection against a truncated dump: a dump truncated inside its
*data* section restores its schema completely, so the tables all exist and are
empty, and any count passes.

What catches a truncated dump is `pg_restore` itself — it cannot read past the
cut, so it errors and exits non-zero and the restore fails, on both the serial
and the parallel path. The floor never sees it, and does not need to.

#### The one thing no count can see: a restore that never ran

A staging database nobody rewrote holds yesterday's data, and yesterday's data
has entirely correct counts. That is the failure behind #343 and #356 — a
nightly restore reporting success while staging silently stayed a day stale —
and it is invisible to every check above, because nothing about the *content* is
wrong. It is only old.

So each restore leaves a receipt: a token minted for that run, written into the
database it just restored along with the backup's path and size. The run reads
it straight back; a later caller reads it whenever it wants to know:

```
$ fraisier db receipt api staging
Actuated: mydb_staging was rewritten 2.4h ago by run 7f3c9e21…
  From backup: /backup/production/db_full_20260810_lz4.dump
```

```
$ fraisier db receipt api staging --max-age-hours 26
Stale: mydb_staging was last rewritten 31.2h ago by run 1a9b…, which is older
than the 26.0h window
```

The window has its own key, because it answers its own question:

```yaml
restore:
  max_age_hours: 48                 # how old the backup *file* may be
  max_actuation_age_hours: 26       # how long ago a restore must have run
```

They are not the same number and must not be shared. `max_age_hours` bounds an
input: how stale an archive the restore is willing to load, where 48h is a
comfortable tolerance. `max_actuation_age_hours` bounds an outcome: how long ago
a restore last rewrote this database. On a nightly cadence, a 48h answer to that
second question passes a staging database whose restore stopped running
yesterday — the failure the receipt exists to catch. It defaults to 26h: a
couple of hours of slack on a nightly, and no more. `--max-age-hours` overrides
it for one run.

The token matters more than the row. A restore that never ran leaves the
*previous* run's receipt behind, so the mere presence of a receipt matches every
time and proves nothing — the check is always against something: a run id, or a
freshness window.

Exit codes, so a monitoring timer can act on it:

| code | meaning |
|------|---------|
| `0`  | a restore rewrote the database inside the window |
| `1`  | the last restore is older than the window — staging is stale |
| `3`  | no receipt, or the check could not run. **Not checked, not passed.** |

`3` is deliberately not `0`: a host that cannot check must not report what a host
that checked and passed reports. It is deliberately not `1` either — a missing
`psql` should not page anyone the way a stale staging database should.

A database restored by hand, or by a fraisier older than v0.65.0, has no receipt
and reads as `MISSING` (exit 3). That is *not proven*, not *stale*.

`--check-heap` adds relation-file mtimes as a second opinion. It is opt-in
because it needs superuser or `pg_read_server_files`, which managed PostgreSQL
commonly refuses, and it never changes the exit code: autovacuum moves mtimes
after a restore that did nothing, so it can pass a database the receipt
correctly calls stale. When the two disagree, both are printed.

It inspects one schema, never summed across schemas — the same rule the
table-count floor follows. Which schema is not asked of the operator: the
restore derived it from the archive's table of contents and recorded it in the
receipt, so a host whose heaps live in `tenant` is checked against `tenant`.
`--heap-schema` overrides it; a receipt naming none falls back to `public`.

---

## Diagnostic Commands

When a deployment fails, the `test-*` commands isolate which component is broken.

### Test git operations

```bash
fraisier test-git my_api production
```

Checks: bare repo exists, remote is reachable, current version, latest version.

### Test install step

```bash
fraisier test-install my_api production
```

Runs the `install.command` in `app_path` and reports the outcome and any error output.

### Test health check

```bash
fraisier test-health my_api production
```

Performs one health check against `health_check.url` and reports HTTP status and response.

### Test database connection

```bash
fraisier test-database my_api production
```

Opens a connection using `database_url` and verifies the database is reachable and the
schema is in the expected state.

### Test the systemctl wrapper

```bash
fraisier test-wrapper my_api production systemctl restart
```

Verifies that the wrapper script is in place, executable, and that the sudo rule allows
the deploy user to invoke it.

---

## Troubleshooting

### Deployment fails immediately

```bash
# Check the last deployment record
fraisier history --fraise my_api --limit 1

# Run full pre-flight check
fraisier validate-deployment my_api production

# Test each component individually
fraisier test-git my_api production
fraisier test-install my_api production
fraisier test-health my_api production
```

### Health check fails after deploy (auto-rollback triggered)

The deployment status will show `ROLLED_BACK`. To investigate:

```bash
fraisier status my_api production
sudo journalctl -u my-api.service -n 100
fraisier test-health my_api production
```

If rollback also failed, an incident file is written to
`/var/lib/fraisier/incidents/<fraise>_<timestamp>.json`.

### Wrapper script errors

`Error: FRAISIER_SYSTEMCTL_WRAPPER not set` or `not executable`:

```bash
# Check the env var is set in the deploy user's environment
sudo -u fraisier env | grep FRAISIER

# Check the script exists and is executable
ls -la $FRAISIER_SYSTEMCTL_WRAPPER

# Regenerate and reinstall if needed
fraisier scaffold
sudo fraisier scaffold-install --yes
```

### Webhook not triggering deployments

```bash
# Check events were received
fraisier webhooks --limit 20

# If events show but no deployment started, check branch_mapping
fraisier validate

# Test manually
curl -X POST http://localhost:8080/webhook \
  -H "Content-Type: application/json" \
  -H "X-GitHub-Event: push" \
  -d '{"ref":"refs/heads/main","repository":{"full_name":"org/my-api"}}'
```

### Config sync regenerated scaffold unexpectedly

During deploy, if `fraises.yaml` changed in git, Fraisier automatically regenerates and
installs scaffold. If the regenerated files differ from what is on disk, systemd units may
be updated. To see what changed:

```bash
git diff HEAD~1 -- fraises.yaml
fraisier scaffold --dry-run
```

### Database migration errors

Migration errors include the migration filename, direction, database error, rollback status,
and recovery suggestions. Read the full error output from:

```bash
fraisier history --fraise my_api --limit 1
fraisier test-database my_api production
```

For a production migration that cannot be rolled back automatically:

```bash
# Check current migration state
fraisier db migrate my_api -e production -d down  # careful: rolls back one step
fraisier db-check
```

### Deployment lock stuck

If a deploy was interrupted, the lock file may be left behind:

```bash
# File-backend lock
ls -la /run/fraisier/

# Remove stale lock (only if no deploy is actually running)
sudo rm /run/fraisier/my_api.lock
```

---

## Upgrading Fraisier

```bash
pip install --upgrade fraisier

# Regenerate scaffold after upgrading (templates may have changed)
fraisier scaffold
git diff scripts/generated/
sudo fraisier scaffold-install --yes
```

---

## Configuration Reference

See the [CLI Reference](./cli-reference.md) for all commands and flags.

For the full `fraises.yaml` schema, all fields are documented inline in the config validator
at `fraisier/config.py`. The key top-level sections are:

| Section | Purpose |
|---|---|
| `name` | Project name; prefixes all generated service and file names |
| `git` | Git provider and webhook secret |
| `scaffold` | Infrastructure generation settings (output dir, deploy user, systemd/nginx defaults) |
| `deployment` | Lock backend, status file path, default timeout |
| `health` | Global health check defaults |
| `notifications` | Slack/Discord/webhook notifications on success/failure/rollback |
| `environments` | Server assignment per environment (for multi-server filtering) |
| `branch_mapping` | Maps git branches to fraise/environment pairs |
| `fraises` | Per-fraise config: type, environments, install, service, database, health_check, nginx |

---

**Last Updated**: 2026-04-01
