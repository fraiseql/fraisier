# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- **The pre-migration dump gate works without `database_url`.** With none
  configured, `has_pending` and the migrations fall back to confiture's own
  connection, but the dump was handed an empty string, which `PgConn` refuses
  (`not a PostgreSQL URL`). Every `migrate` deploy with a migration to apply
  aborted before migrating; the revert left the database untouched. The dump
  now connects to the gated database with libpq's defaults
  (`postgresql:///<name>`: the local socket, as the run-as user).

## [0.102.0] - 2026-12-07

**⚠️ Changes to read before upgrading:** confiture 1.50.0 is a security release
(GHSA-x4q3-282j-v3m6, GHSA-g3f9-chmq-3m7h), and its drift check now fails a
`post_migrate_check` that used to pass on a database whose row-level security,
policies or routine security differ from the tree, and on one whose drift role
cannot read a table with policies.

### Changed

- **confiture 1.50.0 is required** (`>=1.50.0,<1.51`). The drift gate runs its
  `migrate validate --check-live-drift`; measured against PostgreSQL 18 on both
  1.49.0 and 1.50.0, each of these passed the gate on 1.49.0 and fails it on
  1.50.0 with nothing in `escalate`:
  - ⚠️ a table whose `ENABLE` / `FORCE ROW LEVEL SECURITY` differs from the
    tree (new kind `row_security_mismatch`, critical);
  - ⚠️ a routine that runs `SECURITY DEFINER` where the tree says `INVOKER` (or
    the reverse), or whose pinned `search_path` was dropped (new kind
    `routine_security_mismatch`, critical). A changed body alone is still no
    finding;
  - ⚠️ a redefined policy: command, roles, permissive/restrictive, `USING` or
    `WITH CHECK` (`object_definition_mismatch`, was a warning, and `USING
    (true)` in place of the tree's expression was not reported at all);
  - ⚠️ a stray policy, at either `extra_objects` setting, even on a tree that
    declares no policy (`extra_object`, was `info` or nothing);
  - ⚠️ **a policy the drift role cannot compare.** Without a `scratch_url`,
    confiture compares a policy's expressions by having the live server plan
    them, which needs `SELECT` on the table. When the tree spells an expression
    otherwise than PostgreSQL stores it (`IN (1, 2)` is stored as `= ANY
    (ARRAY[...])`) and the drift role (the environment YAML's `database_url`)
    has no `SELECT` on that table, the policy is critical and the deploy fails
    on a database that matches. The migration role usually owns its tables and
    is not affected. If the gate runs as a read-only role, `GRANT SELECT` on
    those tables to it, or set `scratch_url`; the item's message names the
    table.

  A redefined domain is still a warning, and a stray domain, schema or
  extension keeps its grades, so `object_definition_mismatch` and
  `extra_object` stay valid `escalate` kinds; the two new kinds are critical
  and are not. `--exit-codes-json` is unchanged. confiture's other 1.50.0
  changes (`migrate squash --from-build`, `ssh_tunnel` host-key checking,
  `confiture mcp` paths) touch nothing fraisier runs.

## [0.101.0] - 2026-12-06

**⚠️ Changes to read before upgrading:** the webhook no longer takes the git
provider from the request (set `git.provider` or `FRAISIER_GIT_PROVIDER`),
`GET /fraises` needs the deployment token, the root helpers refuse every
request when their unit names no existing `--deploy-user`, and **a deploy socket
now belongs to the deploy user alone**: a program running as another user (a web
application as `www-data`, say) that triggers deploys through it needs
`scaffold.deploy_socket_allowed_group`.

### Added

- **`fraisier ship` tags what it ships.** It used to create no tag at all, so
  a tag-triggered release workflow never ran. The annotated `v<version>` tag
  goes on the commit that lands the version on the branch: the release commit
  of a direct push (pushed right after the branch), or, for `--pr`, the
  squash/merge commit on the base, read from the PR once it has merged. `ship
  --pr` waits for that merge only with `--auto-merge --wait-deploy` (up to the
  new `--merge-timeout`, default 1800 s); otherwise it prints the command that
  tags the version after the merge. An existing tag is never moved, and a
  failure to tag never fails the ship: it warns with the repair command. Turn
  it off with `--no-tag` or `ship.tag: false`. Only a commit on
  `origin/<ship.pr_base>` or origin's default branch is tagged, so a ship from
  a feature branch (or a PR merged elsewhere) warns instead of tagging; and
  ship does not wait for a PR whose auto-merge is not enabled.
- **`fraisier version tag`** tags the commit where the version at `--ref`
  landed, and with `--backfill` every untagged version in the first-parent
  history. `--push` pushes the new tags (and only them) in one push,
  `--dry-run` lists them. Idempotent: tagged versions are skipped, a version
  that lands twice is tagged at its first appearance with a warning; without
  `--ref`, a release commit found only on a feature branch is skipped with a
  warning naming `--ref <sha>`.
- **GitHub Releases, opt-in**: `ship.github_release: true`, or `version tag
  --release`, runs `gh release create v<version> --verify-tag
  --generate-notes` after the tag is pushed, skipping an existing release.
  Off by default, since a project may already release from its tags.

### Changed

- **Deploy sockets belong to the deploy user, mode 0600.** They were
  `www-data:www-data`, mode 0660, so every member of `www-data` could start a
  deploy. `deploy-daemon` now also checks the connecting process
  (`SO_PEERCRED`) and refuses anyone but the deploy user and root. To let
  another group trigger deploys, set `scaffold.deploy_socket_allowed_group:
  <group>` (socket mode 0660, the daemon accepts that group), then re-run
  `scaffold` and `scaffold-install`. `scaffold.socket_user` and
  `scaffold.socket_group`, which were never read, are now refused with a
  message naming the new key.
- **The webhook's git provider comes from configuration only.** `git.provider`
  in `fraises.yaml`, overridden by `FRAISIER_GIT_PROVIDER`, default `github`.
  The `?provider=` query parameter and provider-specific headers no longer
  choose it, and each provider accepts only its own signature header: Gitea
  takes `X-Gitea-Signature` / `X-Gogs-Signature`, no longer
  `X-Hub-Signature-256`.
- **Redelivered webhooks are recognised by their body.** Deduplication keys on a
  SHA-256 of the signed body for every provider, not only GitHub's delivery id
  (still required on GitHub). A delivery refused with 503 while draining can be
  retried.
- **`GET /fraises` and the fraise detail endpoint need the deployment token**
  (`X-Deployment-Token`), like the other API endpoints.
- **The root helpers refuse to serve without a peer check.** The systemctl,
  install and unit-installer helpers answered with only a warning when their
  unit named no `--deploy-user` that exists on the host; they now refuse every
  request with that reason.
- **A deployed unit may start only the project's own units.** `Requires=`,
  `Wants=`, `BindsTo=`, `OnFailure=`, `OnSuccess=`, a timer's `Unit=`,
  `WantedBy=` and `RequiredBy=` must name a unit of the project (or an instance
  of one of its templates) or one of a short list of system targets
  (`multi-user.target`, `network-online.target`, `postgresql.service`, …).
  Ordering keys (`After=`, `Before=`, `PartOf=`, `Requisite=`) are unchanged.
- **`FRAISIER_WEBHOOK_RATE_LIMIT` sets the webhook rate limit**, as documented;
  `FRAISIER_RATE_LIMIT` is still read when it is unset.

### Fixed

- **libpq's `oauth_ca_file` (`PGOAUTHCAFILE`) is known.** A newer libpq
  release added it, and the keyword-table check failed on any machine that had
  it. A child process does not inherit an ambient `PGOAUTHCAFILE`.

- **A failed deploy rolls back to its own environment's previous deploy.**
  Environments of a fraise share one bare repository, and rollback went back to
  its `HEAD`, which another environment's deploy may have moved: production
  could roll back onto the staging branch's code. Each deploy now records its
  commit as `refs/fraisier/deployed/<fraise>/<environment>`. A failed first
  deploy is reported `FAILED` instead of "rolling back" to a commit that was
  never deployed.
- **A fraise configured with `clone_url` deploys.** The bare clone had no fetch
  refspec, so `origin/<branch>` never existed and every deploy failed. New
  clones get one, and so does an existing clone without one.
- **The unit validator reads line continuations as systemd does**: a line
  continues only when it ends in an odd number of backslashes, and comments
  inside a continuation are dropped. A line ending in an even number of
  backslashes is refused.
- **The pgBackRest helper's production guard reads what PostgreSQL reads**:
  `include`, `include_if_exists` and `include_dir` files, parameter names in any
  case (`ARCHIVE_COMMAND`), and server options from `pg_ctl.conf` and
  `postmaster.opts`.
- **A push from another repository deploys nothing.** When a fraise's
  `clone_url` names a hosted repository, the push must come from it.
- **The webhook body is capped** at `FRAISIER_WEBHOOK_MAX_BODY_BYTES` (default
  25 MiB); a larger body gets 413 before its signature is checked.
- **The rate limiter counts per client behind a proxy.** It now honours
  `FRAISIER_TRUSTED_PROXIES` and reads `X-Forwarded-For` from the right.
- **Uploads that need sudo are staged in a private directory** created with
  `mktemp`, not at a predictable path under `/tmp`.

- **`fraisier version bump --no-tag` did nothing.** The flag was accepted
  and ignored. `version bump` does not commit, so it cannot tag; it now
  prints the `fraisier version tag` command to run once the bump has landed,
  and `--no-tag` leaves that line out.

## [0.100.0] - 2026-11-13

### Changed

- **confiture 1.49.0 is required** (`>=1.49.0,<1.50`). Its code and exit code
  for a name that needs quotes (`DIFFER_403`, exit 5) are unchanged, and no gate
  verdict changes: such a tree was already refused before any comparison.
  confiture's `platform.parse_schema` and `platform.introspect` now refuse those
  names too; fraisier calls neither.

### Fixed

- **The drift gate's `DIFFER_403` names the file you wrote.** confiture 1.49
  locates the name in the file it compared, which for the gate is the schema it
  built into a temporary directory, deleted before the report is read. The gate
  now restates that location as the schema file and line, as `confiture build`
  names the file (`at 040_quoted.sql:3`), or as the line of the built schema
  when a custom separator template leaves the file unmarked.

## [0.99.0] - 2026-11-12

**One ⚠️ change to read before upgrading:** a configuration `nginx -t` refuses now
fails `scaffold-install` (exit 1), where it used to skip the reload and report success.

### Added

- **`scaffold-install --only <category>` and `--path <file>` install part of
  the scaffold** ([#501](https://github.com/fraiseql/fraisier/issues/501)).
  Categories are `nginx`, `systemd` and `sudoers` (`scripts` and `ci` are
  accepted and install nothing: they are used in place). The filter runs in
  the rendered `install.sh`, so `nginx -t` and `visudo -c` still guard their
  category, and the diff before the prompt lists the selected files only. The
  root policy changes only for the selected entries, so a partial install needs
  a policy already in place. `scaffold-diff` takes the same options, and
  `sudo fraisier scaffold-diff --apply --only …` installs through
  scaffold-install. A deploy still refuses while anything is pending; its error
  now names the categories and the `--only` command that clears them.

### Fixed

- ⚠️ **A configuration `nginx -t` refuses now fails `scaffold-install`.**
  `install.sh` ran `nginx -t && systemctl reload nginx`, a list `set -e` does
  not stop on: nginx was not reloaded, the install still exited 0 and the root
  policy was written. It now stops with exit 1 and says why.
- **The test suite runs under `git commit`.** git exports `GIT_INDEX_FILE` to
  its hooks, and the pytest hook passed it to every test that builds its own
  repository: 22 errors on commit that `pre-commit run` never showed, and the
  same variable set by hand let a test replace the caller's index. The suite now
  drops git's repository variables before any test runs.

## [0.98.0] - 2026-11-11

**Four ⚠️ changes to read before upgrading:** confiture 1.48 is required and a deploy
no longer installs its view helpers, so remove `view_helpers:` from every confiture
config and run `confiture install-helpers` once on a new database whose migrations call
them; a database URL that still holds `${` is refused; and a deploy updates pg_tviews
when the server runs the next release (tested on 0.1.0-beta.38).

### Changed

- ⚠️ **confiture 1.48.0 is required** (`>=1.48.0,<1.49`), and fraisier's floors
  for the packages it shares with confiture rise to what confiture requires:
  `psycopg` 3.3.0 (every extra that names it), `click` 8.2.1, `rich` 13.7.0,
  `pyyaml` 6.0.1. No version below them installs beside this confiture.
- ⚠️ **A deploy no longer installs confiture's view helpers.** confiture 1.48
  made them opt-in and removed `migration.view_helpers`; fraisier had copied
  its `auto` default and installed them on every deploy's migration and
  `pre_migrate_verify` dry run (and `fraisier db migrate` did through confiture,
  for a config under `db/environments/`). A database that already has them keeps them.
  A new database whose migrations call `confiture.save_and_drop_dependent_views()`
  needs them installed once, by hand: `confiture install-helpers --config …`.
  **Remove `view_helpers:` from your confiture configs:** confiture now refuses
  an unknown `migration:` key (`CONFIG_002`), so a config still carrying it
  fails every deploy before it connects; fraisier's error names the file and
  says to remove the key.
- **`fraisier db migrate` honours the confiture config's `migration:` settings
  wherever the file lives.** It runs `confiture migrate up --config …`, which
  read `strict_mode`, `locking` and `backfill` only from
  `db/environments/<name>.yaml` and took the defaults for a config anywhere
  else; a deploy, which migrates in process, always read them. Both now agree.
- **`restore.template: auto` reads the right ledger.** Its pending-scoped
  preflight passes `--database-url` beside the project's confiture config,
  and before confiture 1.47 that dropped the config's
  `migration.tracking_table`: with a schema-qualified tracking table off the
  connection's `search_path`, the preflight refused (`CONFIG_015`) and every
  restore took the template. confiture 1.47 keeps the config's settings, so
  the decision is made on the pending set again.

- ⚠️ **A database URL that still holds `${` is refused.** It applies to
  `database.database_url` and `database.admin_url`, after `!envvar` resolves them.
  `fraisier validate` reports it, and a deploy refuses it before it connects.
  confiture 1.46 expands `${VAR}` in the URL fraisier passes it in process, while
  fraisier's own children (`pg_dump`, `psql`) read the text as
  written, so one URL would have connected two ways. Name a variable with
  `!envvar NAME` for the whole URL, and percent-encode a literal `${` in a
  password as `%24%7B`. `${VAR}` in `hooks:` and `notifications:` is unchanged.
- ⚠️ **A deploy updates pg_tviews when the server runs the next release.**
  confiture (1.45.0 and later; this release requires 1.48) makes `migrate up` run
  `ALTER EXTENSION pg_tviews UPDATE` under the migration lock, before applying
  anything, when PostgreSQL has loaded a pg_tviews library one release past the
  database's catalog. The update re-derives every TVIEW. The deploy logs a
  warning when it ran (`pg_tviews 0.1.0-beta.37 updated to 0.1.0-beta.38: migrate
  up ran ALTER EXTENSION pg_tviews UPDATE …`); confiture's result does not say.
  A catalog older than the release before is never touched: see the
  `PG_TVIEWS_NOT_UPDATED` entry below.
- **fraisier is tested on pg_tviews 0.1.0-beta.38** (the `tviews` CI leg), and
  its advice for a pg_tviews older than read contract 2 follows confiture's
  `CONFIG_014`: a release updates only from the one before it, so install
  beta.38, restart PostgreSQL, and create the extension and its TVIEWs again by
  hand with `confiture migrate up --recreate-pg-tviews --config …`. It no longer
  names `pg_tviews_reregister_all()`, which the update now runs itself.
  beta.38 is the first release whose update re-derives a TVIEW that reads a
  materialized view, a foreign table or a sequence; on beta.37 such a TVIEW
  aborted the update for the whole database (`cannot have triggers`). beta.38
  runs on PostgreSQL 18 only, and updates only from beta.37: a database on
  beta.36 or older is recreated.

- **ruff 0.17.4** in both the pre-commit hook and `uv.lock`. No code change:
  both ruff gates are clean.

### Fixed

- **A confiture config confiture refuses stops `fraisier db migrate`, the
  drift gate and the template preflight before they start a child.** fraisier
  read such a config as unreadable and left it to the child, which refused it
  as its own exit; it now gives the deploy's own message, naming the file, each
  refused field and, for `view_helpers:`, the fix. A missing file, or a field
  the file leaves out (`database_url`), is still the child's to report.
- **`restore.template: auto` says why its preflight gave no answer.** When
  confiture's pending-scoped preflight could not judge (no database to connect
  to, a config it refuses), the restore logged "the preflight payload could not
  be read" and took the template. It still takes the template, and now logs
  confiture's code, message and remedy, e.g. `confiture preflight exited 5:
  CONFIG_002: …`.
- **A confiture config may name its URL with `${VAR}`.** confiture 1.46
  expands `${UPPER_NAME}` in a config's `database_url` and `scratch_url` when
  it connects. fraisier read the text as written, so it refused such a config
  as "not a PostgreSQL URL" before every confiture child, and the drift gate
  could not compare it with the deploy's URL. It now reads both through
  confiture's own `Environment`, checks the expanded URL, and refuses an unset
  variable by name before anything starts. fraisier's own
  `database.database_url` still refuses `${` (see above).
- **A backup where confiture ran and applied nothing is not a failed ledger
  restore.** The restore preflight's #262 guard counted confiture's own tables
  (the checkpoint and lock-holder tables, and the `confiture` schema that
  `confiture install-helpers` creates) and fraisier's restore receipt as application
  objects beside the empty ledger, and refused. It now leaves out what
  confiture names as its own (`ledger.bookkeeping_tables()` /
  `bookkeeping_schemas()`) and fraisier's `fraisier` schema.
- **fraisier reads pg_tviews 0.1.0-beta.35 and later.** They offer read contract
  3, which fraisier refused as "newer": every TVIEW check, rebuild and status
  failed with "upgrade fraisier". What fraisier reads (the registry,
  `pg_tviews_rebuild_all`, `pg_tviews_profile`) is unchanged in contract 3, so
  it now reads contracts 2 and 3, as confiture 1.45 does.
- **The empty-TVIEW probe names the fix that works from beta.35**
  ([#504](https://github.com/fraiseql/fraisier/issues/504)). From beta.35 a
  backing view is its TVIEW owner's alone, so a deploy role holding
  `SELECT` on `tv_<entity>` is refused it all the same, and the
  `GRANT SELECT` fraisier named fixed nothing. It now names
  `GRANT <TVIEW owner> TO <role>` there, and still names `GRANT SELECT` on
  beta.34 and earlier.
- **A pg_tviews catalog a deploy cannot update is its own failure,
  `PG_TVIEWS_NOT_UPDATED`.** confiture's `CONFIG_016` reached the deploy as a raw
  confiture error whose hint names a command that refuses without `--config`.
  It is now a database failure that applied nothing, says which release the
  database is still on, and names the fix: the full `--recreate-pg-tviews`
  command to run by hand for a catalog no update reaches, the privilege to grant
  when the update refused a TVIEW whose owner may no longer read its sources
  (`42501`), or a restart when PostgreSQL still runs the old library. `migrate
  down` reports it the same way.
- **`pre_migrate_verify: true` no longer fails every pg_tviews upgrade.** Its
  dry run updates nothing, and confiture refuses a dry run between the restart
  and the update. fraisier now runs the update first, under confiture's
  migration lock, then verifies against the updated catalog. A refused update is
  `PG_TVIEWS_NOT_UPDATED`, as for any deploy.
- **A TVIEW migration refused for want of `TRIGGER` names the grant.** From
  pg_tviews 0.1.0-beta.36 a TVIEW whose definition reads another role's table
  needs `TRIGGER` on it; the deploy now says `GRANT TRIGGER ON <table> TO <role>`.
  beta.36's other new refusals, `42P13` (a `search_path` not ending in
  `pg_temp`) and `42710` (a GraphQL type name already taken), already carry
  PostgreSQL's hint with the fix.

## [0.97.0] - 2026-11-06

**Two ⚠️ changes to read before upgrading:** the API vhosts now need nginx's brotli
module unless `scaffold.nginx.brotli: false` (#500), and a scheduled fraise's deploy now
reconciles its units, failing on drift by default (#506).

### Added

- ⚠️ **The API vhosts compress JSON with gzip and brotli**
  ([#500](https://github.com/fraiseql/fraisier/issues/500)). Debian's stock
  `nginx.conf` compresses `text/html` alone, so every JSON and GraphQL
  response went out uncompressed. Every HTTPS vhost now compresses
  `application/json` and `application/graphql-response+json` (1 KiB and up,
  level 5); a 28 KB JSON response measured 2.6 KB with gzip and 1.2 KB with
  brotli. **brotli is on by default and needs nginx's brotli module**,
  `libnginx-mod-http-brotli-filter` (Debian 12/13, Ubuntu 24.04; not Ubuntu
  22.04). `sudo fraisier scaffold-install` installs it, and refuses before
  changing anything where it cannot; `fraisier setup` refuses unless it is
  loaded. Set `scaffold.nginx.brotli: false` to keep gzip alone. The vhosts
  change when an operator runs `sudo fraisier scaffold-install`, as for any
  nginx change; a deploy does not install them. Until then, a deploy that
  changes `fraises.yaml` stops at the changed vhost, reported as a
  `pending operator install`.

### Fixed

- ⚠️ **Four deploy steps that never ran now do**
  ([#506](https://github.com/fraiseql/fraisier/issues/506)). They read the
  project's config from an attribute that none of the deployers built by
  the CLI, the daemon or the webhook had, so each one did nothing. They now
  read the server's `fraises.yaml` (`FRAISIER_CONFIG`, or
  `/opt/fraisier/fraises.yaml`), the file the deploy installs:
  - **A deploy with `restore_migrate` and `restore.source: pgbackrest`
    works.** It always failed in `prepare` with `AssertionError:
    pgbackrest_socket not configured`, before anything was stopped. Without
    a readable deployed config it now refuses and names the file.
    `fraisier db restore` was not affected.
  - **A scheduled fraise's deploy reconciles its units**, as
    `scheduled.auto_install` documents. **This changes what such a deploy
    does:** a missing unit is installed, and with the default
    `on_drift: fail` a unit that differs from the render **fails the
    deploy**. Set `on_drift: overwrite` or `skip` to choose otherwise.
  - The `sudo -u` install fallback checks path ownership before it runs
    the install command: a wrong-owner venv is removed and recreated, and
    a wrong-owner `app_path` is refused.
  - The sandbox-write refusal names the unit,
    `fraisier-<project>-webhook.service`.

- **A deploy whose commit changes only a template re-renders the scaffold**
  ([#502](https://github.com/fraiseql/fraisier/issues/502)). The deploy never
  copied `scaffold.template_dir` to the server: it looked the setting up on a
  config object no deploy path sets, and skipped the copy without a word. The
  server kept the templates `fraisier bootstrap` uploaded, change detection
  hashed that frozen copy, and a template-only commit changed nothing, so
  `scaffold-diff` compared against a stale render. A `fraises.yaml` change
  did re-render, but with the old templates. The deploy now reads
  `template_dir` from the `fraises.yaml` it installs. The first deploy after
  upgrading copies the current templates and, where they differ from the
  ones on the server, re-renders. If that render changes a file only an
  operator installs (nginx, sudoers, sockets), the deploy stops as for any
  such change, until `sudo fraisier scaffold-install` installs it.

- **The first deploy after a fraisier upgrade re-renders the scaffold
  state.** Change detection hashes `fraises.yaml` and `template_dir`, not
  fraisier's own templates, so after an upgrade the state tree kept the old
  version's render until the config next changed, and `scaffold-diff`
  compared the host against it. The deploy now records which fraisier
  rendered the tree (`.scaffold_rendered_by`, beside the config hash) and
  re-renders when that changes. It installs nothing: what the new templates
  change on the host is installed by `sudo fraisier scaffold-install`, and
  an upgrade does not stop the next deploy. A failed re-render is logged and
  retried on the next deploy.
- **Every hint that names `scaffold-install` gives the command that works.**
  `scaffold-install` refuses a non-root caller and renders its own tree, so
  the `fraisier scaffold-install` and `fraisier scaffold && fraisier
  scaffold-install` that deploy errors, `doctor`, the validators and the
  CLI's next steps printed exited 1. They now say
  `sudo fraisier scaffold-install`. A deploy stopped by a pending operator
  install says so and names it, instead of advising a retry that cannot help.

## [0.96.1] - 2026-11-05

### Fixed

- ⚠️ **A rebuild could drop the database and then fail to recreate it.**
  The `rebuild` strategy drops and recreates the database through
  `admin_url`. Dropping a database needs only ownership; creating one needs
  `CREATEDB`. So when the `admin_url` role owned the database but lacked
  `CREATEDB`, the rebuild dropped it, failed on `createdb` with only an exit
  status, and left no database. The rebuild now checks the role before it
  drops anything, and refuses with the role's name and the fix
  (`ALTER ROLE … CREATEDB`).
- **`fraisier validate-deployment` accepts a real `database:` block.** Its
  `database_config_complete` check required `host`, `dbname` and `user`,
  keys no fraisier config has, so every environment with a database failed
  it and the command exited 1, including the config `fraisier init` writes.
  It now gives the config loader's verdict on the block: a strategy fraisier
  knows, the `admin_url` that strategy needs, and URLs fraisier can read.
- **The config `fraisier init` writes loads.** The `django` and `rails`
  templates gave `development` the `rebuild` strategy with no `admin_url`,
  which the loader refuses. They now set `admin_url: postgresql:///postgres`
  (libpq's default socket, peer authentication), with a comment that the
  deploy OS user needs a PostgreSQL role with `CREATEDB`.
- **`validate-deployment` reports a config the loader refuses as an error,
  not a traceback.** It prints the loader's message, which names the field
  and the fix, and exits 1.

## [0.96.0] - 2026-10-31

### Fixed

- **`fraisier test-database` connects**
  ([#498](https://github.com/fraiseql/fraisier/issues/498)). It imported
  `psycopg2`, which fraisier does not ship, so since it was added every run
  printed "psycopg2 not installed". It now uses `psycopg` and the same
  connection as a deploy. It shows `user@host[:port]/dbname`; the masked URL
  it showed before could still print a `?password=`.
- **Two URLs name one database when libpq connects both to the same place**
  ([#496](https://github.com/fraiseql/fraisier/issues/496)). The drift gate's
  "same database" check and the pgBackRest cluster-collision check parsed URLs
  their own way. They now read them as libpq does: escapes decoded, the last
  repeated parameter winning, `?dbname=` over the path, `?host=`/`?port=`
  over the netloc, an omitted port being 5432, a `hostaddr` being where
  libpq actually connects. Each used to give a false
  "same" or "different". A confiture config `database_url` that fraisier
  refuses makes `post_migrate_check` refuse instead of guessing.

- **A restore refuses a connection it would fail on before it drops
  anything.** A multi-host `admin_url` let a dump restore stop the service,
  drop and recreate the database, and only then fail at `pg_restore`, which
  takes one host. pgBackRest's checks after the cluster starts could fail over
  to another host. `restore_migrate` and `fraisier validate` now refuse it. The
  migration's own connection (`database_url`, or the confiture config's when
  the deploy names none) and step 8's `migrate preflight` child are checked
  before step 1 too, so a refusal of theirs no longer fires after the drop.

### Security

- **Connections fraisier opens itself ignore ambient `PG*` too**
  ([#496](https://github.com/fraiseql/fraisier/issues/496)). confiture's
  migration session (preflight, `migrate up` and `down`, the status probes,
  the rebuild's re-baseline), the pgBackRest refresh checks, the pg_tviews
  reads, `doctor`'s `pg_tviews_contract`, the history database and `fraisier
  test-database` connected with the bare URL, so libpq filled everything it
  left out from the environment. A user-less `admin_url` connected as
  `PGUSER`, not the OS account its children used; `PGOPTIONS` reached the
  session, the schema change's included; a `PGPORT` moved a socket URL's
  migration to another cluster. They now pass every keyword the URL leaves
  out explicitly, as libpq's default, so they reach the server, user and
  database a child does, with the same operator defaults. fraisier hands
  confiture the migration's connection. A static check flags an in-process
  connect or confiture session that skips this; it reads syntax, so it is a
  heuristic, and cannot see a connection a dependency opens.
- **A confiture child that reads its URLs from its config drops ambient
  `PG*` too.** `confiture migrate`, `rebuild` and `status`, the drift gate's
  `migrate validate` and restore step 8's `migrate preflight` inherited
  fraisier's whole environment. They now get the environment every child
  gets, with no URL's values in it, since the drift child also connects to
  the config's `scratch_url`. Each URL the config names is refused as a child
  of fraisier's own would be. A declared drift gate that would stop the
  deploy is checked before the migration, since its child is the only one
  that reads `scratch_url`.
- **confiture's `audit` and `backup` hooks read their URL through `PgConn`.**
  fraisier registers them from `database.hooks`, and passed their
  `database_url` unread. An enabled hook's URL is now checked before the
  migration, and the deploy refuses one `PgConn` refuses, naming the hook
  but never the URL. `audit` opens its connection through the pinned
  conninfo (confiture 1.44's `AuditConfig.connection_factory`), and
  `backup` runs `pg_dump` in the environment every fraisier child gets
  (`BackupConfig.env`,
  [fraiseql/confiture#799](https://github.com/fraiseql/confiture/issues/799)):
  neither reads an ambient `PG*` variable any more. Every `!envvar` in an
  enabled hook's block is resolved (it never was), and one that is unset
  stops the deploy too, where registration would skip the hook.
- **`fraisier db exec` with no `admin_url` names its target.** It runs psql
  on `database.name` in the operator's own environment, on purpose, and now
  first prints to stderr the host or socket, port, user and database libpq
  resolves, tagging each one a `PG*` variable decided, and an ambient
  `PGSERVICE`, whose service file it does not read. Over `ssh:` it names the
  database and says the remote login's environment decides the rest. Never a
  password.
- **The scaffolded database scripts name their target, and `db_reset.sh`
  guards its drop.** `backup.sh` and `db_reset.sh` print the same line on
  stderr; `db_deploy.sh`, whose confiture URL decides first, lists the libpq
  variables set, a password's value never. `db_reset.sh` refuses to run while `PGHOST`,
  `PGHOSTADDR`, `PGPORT`, `PGSERVICE` or `PGDATABASE` is set, unless
  `FRAISIER_RESET_ALLOW_PG_ENV=1`, and drops each database only once its name
  is typed back or given as `--yes=<dbname>`.
- Still outside: `fraisier db exec` with no `admin_url`, and a manual run of
  the scaffolded scripts, which read the shell's `PG*`. See "What the URL does not cover" in
  `docs/security.md`.
- **An ambient `PGSERVICE` is refused**, whatever its value. A connection
  fraisier opens itself cannot drop it: libpq reads it even when every other
  keyword is given, a service file fills whatever is left, and an empty
  `service=` names a service called `""`. The deploy refuses it before
  anything runs, as do `doctor` and `fraisier validate` for a URL written in
  `fraises.yaml`, and they name the fix: unset it, and put the connection in
  the URL. A `PGSERVICE` in the remote login's environment on an `ssh:` host
  is still dropped there.
- **An ambient `PGTZ`, `PGDATESTYLE` or `PGGEQO` is refused** for the same
  reason. libpq sends them as startup settings, with no keyword a connection
  could pin them by, and an ambient value outranks even `options`. Children
  drop them with every other `PG*`; a connection fraisier opens itself
  cannot, so the deploy refuses them before anything runs.
- **Restore's own children drop ambient `PG*` too.** pg_restore, its
  `pg_restore -l` listing, the post-load `ANALYZE` and the deferred matview
  refresh, all started by confiture, inherited fraisier's environment, so a
  `PGOPTIONS`, `PGUSER` or `PGSSLMODE` in the deploy user's shell reached
  them. They now get the same environment as every other child fraisier
  starts: the URL's own values plus the operator defaults. confiture's
  `--min-tables` check reads its unset keys from it too, and the three libpq
  refuses empty (`sslcertmode`, `min_protocol_version`,
  `max_protocol_version`) are pinned at the values a clean environment
  resolves them to. fraisier no longer
  writes the URL's other libpq keys into its own `os.environ` for the
  duration of a restore.

### Changed

> ⚠️ **Upgrade note.** If the deploy user's environment, a unit's
> `Environment=`, or the shell running `fraisier` exports `PGSERVICE`, `PGTZ`,
> `PGDATESTYLE` or `PGGEQO`, unset it: v0.95.0 ignored `PGSERVICE` and let the
> other three reach the connections it opened itself, and v0.96.0 refuses to
> run. A session default belongs to the role or the database
> (`ALTER ROLE … SET timezone`). `fraisier validate` reports it when a
> `fraises.yaml` URL is written out; behind `!envvar`, the deploy refuses it
> before anything runs.

> ⚠️ **Upgrade note.** `FRAISIER_DB_URL` (the history database) and a
> confiture config's `database_url` and `scratch_url` are now read by
> `PgConn`, as `fraises.yaml`'s URLs already were. One that names no
> database, or carries a keyword libpq has no environment variable for
> (`keepalives`, `sslpassword`, `tcp_user_timeout`,
> `fallback_application_name`, …), is refused where v0.95.0 connected:
> `fraisier db-check` and the history migrations for `FRAISIER_DB_URL`, the
> deploy's migration and the confiture children for a confiture config. Drop
> the keyword, or name the database.

> ⚠️ **Upgrade note.** An enabled `database.hooks.audit` or
> `database.hooks.backup` whose `database_url` `PgConn` refuses now stops the
> deploy before the migration, where v0.95.0 handed it to confiture unread.
> That includes a literal `"${DATABASE_URL}"`: it was never expanded in that
> block, so the hook could not connect. Write `!envvar DATABASE_URL`. An
> `!envvar` in an enabled hook's block that is unset stops the deploy too.

> ⚠️ **Upgrade note.** A re-rendered `db_reset.sh` asks for each database's
> name instead of `yes`, and refuses to run while `PGHOST`, `PGHOSTADDR`,
> `PGPORT`, `PGSERVICE` or `PGDATABASE` is set. A script that piped `yes`
> into it passes `--yes=<dbname>` for each database instead; export
> `FRAISIER_RESET_ALLOW_PG_ENV=1` to reset with one of those set.

> ⚠️ **Upgrade note.** A `restore_migrate` environment whose `admin_url`
> names more than one host (`postgresql://h1,h2/…`) no longer loads: a
> restore needs exactly one, and a pgBackRest restore's checks after the
> start could otherwise fail over to another host. Name the one host.

- **confiture 1.44** (`fraiseql-confiture>=1.44.0,<1.45`). 1.43 adds
  `RestoreOptions.env`
  ([fraiseql/confiture#792](https://github.com/fraiseql/confiture/issues/792)),
  which restore now passes; 1.44 adds `BackupConfig.env` and
  `AuditConfig.connection_factory`
  ([fraiseql/confiture#799](https://github.com/fraiseql/confiture/issues/799)),
  which the hooks now get. The drift gate gives the same verdicts as on 1.40.
  Two changes from 1.42 reach a deploy:
  - ⚠️ A materialized view or view dropped and created again in one
    migration, and a CHECK dropped and added again under the same name, are
    no longer `destructive`. confiture rates them `lock_risky`/`reversible`
    and the migration reversible. So a `restore_migrate` deploy with
    `restore.template: auto` no longer copies the database first for them:
    `migrate down` is the rollback. A new table's index is `additive` and
    window-safe; a volatile `ADD COLUMN` default is `lock_risky`.
  - A pending migration that still carries a `-- confiture:backfill`
    placeholder, written by 1.42's `migrate diff --generate`, is refused
    before anything applies. Fill it in, or write `-- confiture:backfill
    none`. No setting overrides it. See "Unfinished backfill placeholders" in
    the deployment guide.
- **`BackupHookConfig` and `AuditHookConfig` have confiture's fields.** They
  describe `database.hooks.backup` and `.audit`, whose keys reach confiture's
  `BackupConfig` and `AuditConfig` as keyword arguments. But they had
  `retention_days`, `compress` and `audit_dir`, which confiture does not
  take, so a block written to them was logged and skipped at registration.
  They now have `backup_dir`, `database_url`, `max_backups` and `compression`,
  and `database_url`, `signing_key` and `environment`. The config loader
  never built them, so a `fraises.yaml` reads as before.

### Removed

- **`ValidationRunner.run_operational`**, with its git, SSH and database
  probes. No command called it, and its database probe read
  `database.host`/`database.port`, which the config does not define, so it
  checked `localhost:5432` whatever the URL named. `fraisier validate` and
  `validate-deployment` are unchanged.

## [0.95.0] - 2026-10-27

### Fixed

- **`ssh:` runs commands again** ([#494](https://github.com/fraiseql/fraisier/issues/494)).
  Since v0.8.0 every `SSHRunner` command, and every `upload_tree`, exited 127
  on a real host. The command reached the remote shell as one quoted word,
  which the shell looked up as a program name. `ssh:` deploys, `bootstrap`,
  `validate-remote`, `repair-remote` and the MCP server's remote calls run
  commands again. Now that uploads work, a tree `upload_tree` writes under
  sudo is owned by root. Before, it kept the operator's local uid or the SSH
  user, and bootstrap runs the uploaded `install.sh` as root.
- **A database URL means what libpq says it means, on every path**
  ([#493](https://github.com/fraiseql/fraisier/issues/493),
  [#495](https://github.com/fraiseql/fraisier/issues/495)). A percent-encoded
  password, a `?password=`, a `?dbname=` or a socket named only in `?host=`
  now works on the psql, pg_dump, pg_restore, createdb and dropdb paths, in
  restore and in the restore preflight, as it already did for confiture. A `+`
  in a `?password=` is no longer read as a space, in restore or in the
  deploy's `statement_timeout` URL.
  A `#` is an ordinary character, as it is to libpq: a password containing
  one is now taken off argv like any other, and a database rename no longer
  splits the URL there. A trailing `&` and `?ssl=true` (libpq's
  `sslmode=require`) are accepted, as libpq accepts them.
- **A CREATEDB-only `admin_url` can run the restore preflight.** Since
  v0.68.0 the preflight's psql asked for `lc_messages=C`, a superuser-only
  setting, so the server refused every connection a non-superuser admin role
  made. Statement failures are now told apart by their SQLSTATE, which the
  server never translates.

### Security

- **`ssh:` no longer puts `env` values on a command line**
  ([#492](https://github.com/fraiseql/fraisier/issues/492)). They used to
  appear on the argv of the local `ssh` and of the remote shell, where any
  user on either host can read them. That includes the database password that
  v0.94.0 moved into `PGPASSWORD` for the deploy size query and the
  `post_migrate` steps. They now travel on the command's stdin. With
  `sudo_password`, a wrong password costs one sudo attempt, and the
  environment never reaches sudo. A Docker Compose rollback hands the host
  `IMAGE_TAG` alone, not the operator's whole environment.
- **No database password on argv anywhere.** Two more launches put one there:
  `fraisier db exec` (locally and over `ssh:`) and the `backup` hook's
  `pg_dump`. A static check now fails the build when any `psql`, `pg_dump`,
  `pg_restore`, `createdb`, `dropdb` or `confiture` launch builds its own URL
  or environment.
- **Ambient `PG*` variables no longer steer a deploy's children.** Every
  libpq client and confiture that fraisier starts gets the URL's own `PG*`
  values, plus only these from the environment: `PGSSLROOTCERT`, `PGSSLCERT`,
  `PGSSLKEY`, `PGSSLCRL`, `PGSSLCRLDIR`, `PGPASSFILE`, `PGREQUIREAUTH`,
  `PGCONNECT_TIMEOUT`, `PGAPPNAME`. A `PGSERVICE`, `PGUSER` or `PGOPTIONS` in
  the deploy user's environment, or in `/etc/environment` on a host reached
  over `ssh:`, used to override the URL or fill in what it left out. In-process
  connections (pgBackRest checks, pg_tviews reads) still read the environment
  for keys the URL omits: [#496](https://github.com/fraiseql/fraisier/issues/496).
  Restore's own children are confiture's
  ([fraiseql/confiture#792](https://github.com/fraiseql/confiture/issues/792)).
- **An ambient TLS or GSS policy fails closed instead of being dropped.**
  `PGSSLMODE`, `PGSSLCERTMODE`, `PGSSLNEGOTIATION`, `PGSSLMINPROTOCOLVERSION`,
  `PGSSLMAXPROTOCOLVERSION`, `PGGSSENCMODE`, `PGCHANNELBINDING`,
  `PGKRBSRVNAME` and `PGGSSLIB` no longer reach a child, so an exported
  `PGSSLMODE=verify-full` would otherwise have become libpq's `prefer` without
  a word. When one is set and a TCP URL does not set that keyword, the deploy,
  `fraisier validate` and `fraisier doctor` refuse, whatever the value, and
  name the fix (`?sslmode=verify-full`). Over `ssh:` the remote login's
  environment is checked the same way (exit 123). Unix-socket URLs are exempt.
- **Validation errors no longer echo a database URL**, which printed its
  password.

### Added

- **Who each connection actually is.** A deploy asks the server
  `current_user`, `current_database()` and its address once for each database
  URL it uses, logs `connected as <user> to <db> on <host> (role: app)` at
  INFO, and records it per role in the deployment status. `fraisier status`
  shows it for the environment asked about, without connecting. `fraisier
  doctor` gains `database_connected_as`, which connects and prints one line
  per fraise, environment and role, with the sslmode it uses (`prefer (no
  certificate check)` when the URL pins none), or the reason a deploy would
  refuse the URL.

### Changed

> ⚠️ **Upgrade note.** Run `fraisier validate` on each host before
> upgrading. It now refuses a database URL, naming the field, that a deploy
> would refuse before it does anything.
>
> If a host exports any of `PGSSLMODE`, `PGSSLCERTMODE`, `PGSSLNEGOTIATION`,
> `PGSSLMINPROTOCOLVERSION`, `PGSSLMAXPROTOCOLVERSION`, `PGGSSENCMODE`,
> `PGCHANNELBINDING`, `PGKRBSRVNAME` or `PGGSSLIB` (in the deploy user's
> environment, a unit's `Environment=`, or `/etc/environment` on an `ssh:`
> host), move it into each TCP URL: `PGSSLMODE=verify-full` becomes
> `…/dbname?sslmode=verify-full`.

- A database URL is refused when it:
  - is a key=value conninfo string (`host=… dbname=…`): use the URL form;
  - has `?service=`: a service file outranks environment variables, so the
    URL's other values would lose to it;
  - names no database (`postgresql://app@db`): add `/dbname`. A URL with no
    user is still fine and connects as the OS account;
  - has a libpq keyword with no environment variable (`keepalives`,
    `fallback_application_name`, `sslpassword`, …), which used to be dropped
    silently, or a keyword libpq does not know;
  - has a malformed `%` escape, a `%00`, a query parameter without `=`, or an
    unencoded `@` in the password (encode it as `%40`).
- Restore refuses a multi-host URL.
- On a host whose libpq is older than 18, a newer keyword (`sslnegotiation`,
  `min_protocol_version`, …) passes validation, but that libpq ignores its
  environment variable.
- Under `ssh:` with `sudo_password`, the remote host needs sudo's
  `timestamp_timeout` above 0, which is sudo's default. With 0, commands fail
  (exit 124 or 1) and leak nothing.
- `CommandRunner.run` refuses an `env` key that is not a shell name, and
  takes `scrub_pg=True` to drop ambient `PG*` from the child's environment,
  locally and on the remote host.
- `fraisier db exec` over `ssh:` runs through `SSHRunner`, like every other
  remote command.
- The `backup` hook fails with the URL's problem instead of running `pg_dump`
  on a URL fraisier would refuse. That includes a bare database name in its
  `database_url`, which `pg_dump` used to accept.
- `restore_migrate` resolves its `admin_url` like every other strategy:
  a refusal names `admin_url:`, and the deploy records the admin identity.

Core parity: [fraiseql/fraisier-core#105](https://github.com/fraiseql/fraisier-core/issues/105).

## [0.94.0] - 2026-10-26

### Security

- **No database password goes on a child process's command line**
  ([#491](https://github.com/fraiseql/fraisier/issues/491)). Five calls handed
  a full database URL to a child as an argument, where any local user can read
  it through `ps` or `/proc/<pid>/cmdline`:
  - the restore preflight's `confiture migrate preflight --against`
    (the `database.admin_url` superuser password)
  - the restore template decision's `--database-url`
  - the migrate/rebuild strategies' `psql <url> -f`, which also receives the
    admin URL
  - the deploy recorder's database-size query
  - each `post_migrate` step

  Each now passes the URL without its password and puts the password in the
  child's `PGPASSWORD`. That covers a password in the userinfo and one in a
  `?password=` parameter. Only password URLs were exposed; the peer-auth socket
  form carries none. When a fraise runs over `ssh:`, the remote command line
  still carries the password, as an exported `PGPASSWORD` where it used to
  carry the URL. `CommandRunner`'s local runner now adds a caller's `env` to
  its own environment instead of replacing it.

### Removed

- **install.sh reads only the deployment lock to tell whether a deploy is in
  flight** ([#489](https://github.com/fraiseql/fraisier/issues/489)). The
  `--deploy-in-flight` option, the `FRAISIER_DEPLOY_IN_FLIGHT` and
  `FRAISIER_VIA_SCAFFOLD_INSTALL_HELPER` variables, and `scaffold-install`'s
  forwarding of the first variable as the flag are gone. Since #433 the root
  helper applies units itself and never runs install.sh. Since #486 no deploy
  runs `scaffold-install`. So install.sh's one caller is an operator's
  `sudo fraisier scaffold-install`, and sudo strips the environment. What
  changes: `install.sh --deploy-in-flight` now fails with "Unknown option"; a
  variable left in a root shell no longer suppresses a restart; and the
  scaffold-install-helper socket is always restarted. A webhook or deploy-socket
  restart is still deferred while a deploy holds its lock.

## [0.93.0] - 2026-10-25

### Fixed

- **A deploy that cannot reach the scaffold-install helper now fails at once
  and names the fix** ([#486](https://github.com/fraiseql/fraisier/issues/486)).
  It used to fall back to `fraisier scaffold-install --output-dir <state_dir>` in
  a subprocess. Since #433, `scaffold-install` refuses `--output-dir` and refuses
  a non-root caller, so that fallback always failed, and the deploy reported the
  subprocess's refusal instead of the cause. The deploy now says whether the
  helper socket is missing or present but not answering, and tells the operator
  to run `sudo fraisier scaffold-install` once. The saved config hash is dropped
  too, so the next deploy asks again instead of reading "config unchanged".
- **An irreversible-migration refusal names `allow_irreversible: true`**
  ([#487](https://github.com/fraiseql/fraisier/issues/487)). confiture's
  refusal said "Use require_reversible=False", a library argument an operator
  cannot set, and fraisier's own preflight pointed at `--no-rollback`, which
  only turns off the health-check rollback. Both now name the environment
  setting.
- **fraisier's migrate preflight reads confiture's reversibility verdict**
  (#487). It used to look only for a `.down.sql` beside each pending
  `*.up.sql`, so a `.py` migration whose `down()` does nothing passed it and was
  refused later by `migrate up`, after the pre-migrate dump had run. It is now
  refused at preflight, with every irreversible pending migration named.
- `docs/deployment-guide.md` no longer presents `--no-rollback` as the way to
  deploy an irreversible migration.

## [0.92.0] - 2026-10-25

### Changed

- **confiture 1.40: the restore-template rule reads confiture's own
  `reversible` verdict** ([#484](https://github.com/fraiseql/fraisier/issues/484)).
  `fraiseql-confiture>=1.40.0,<1.41`. confiture's preflight now says itself
  whether `migrate down` can undo the pending set (fraiseql/confiture#754).
  `restore.template: auto` takes the copy unless that verdict is `true` and no
  pending migration is a known blocker; a payload without it takes the copy. The
  reason now names a `.py` migration whose `down()` is empty, one whose `down()`
  confiture cannot verify, a `-- confiture:irreversible` marker on its own, and
  an unparseable file. On every case captured from 1.39 and 1.40, the decision
  itself is unchanged.

### Fixed

- **`docs/deployment-guide.md` now explains the two scaffold trees** (#284). The
  v0.51.0 entry said "Two trees: `output_dir` and `state_dir`" had been written
  down; it never reached `main`. It is there now, checked against the code
  (since #433 the root helper reads a deploy's render from the `state_dir` its
  root policy names). `fraisier setup`'s step list matches what setup does (it
  had dropped half the steps), and a test ties each documented fact to the code.
- A test now holds `force_repopulate_worktree` to its promise that untracked
  files (generated files, a virtualenv, the worktree's `.git` pointer) survive a
  forced repopulate.

### Upgrade note

**⚠️ A `.py` migration whose `down()` does nothing now stops a `migrate`
deploy.** confiture 1.40 counts it as irreversible, so without
`allow_irreversible: true` on the environment the deploy is refused before
anything applies. Before, it applied, and a later `migrate down` deleted its
ledger row while leaving its changes in place. Give it a real `down()`, or set
`allow_irreversible: true`.

**⚠️ A rollback by `migrate down` across such a migration now reports
`rollback_failed`** (confiture `ROLLBACK_600`), with nothing changed, where it
used to report success. Under `restore.template: auto` it is not reached: the
rule takes the template for that migration first.

## [0.91.0] - 2026-10-24

### Changed

- **A restore takes its rollback template only when a migration needs it**
  ([#481](https://github.com/fraiseql/fraisier/issues/481)). New key
  `restore.template: auto | always | never`. Under `auto`, the default with
  `create_template: true`, step 8 runs confiture's static `migrate preflight
  --scope pending` against the restored database. It skips the full-database copy
  when nothing is pending, or when every pending migration has a down, is
  transactional, is not destructive-gated and has only additive, reversible or
  lock-risky changes. A `.py` migration, an unparseable file, a dropped column or
  any doubt takes the copy. Without a template, the rollback is `migrate down`
  over the migrations the run applied. The log, `fraisier db restore` and the
  restore receipt (`template_taken`, `template_reason`, shown by `fraisier db
  receipt`) say whether the copy was taken and which migration forced it. See
  "When a restore takes its rollback template" in `docs/deployment-guide.md`.
- **ruff 0.17.2** in both the pre-commit hook and `uv.lock`. No code change:
  both ruff gates are clean.
- **CI's test service runs PostgreSQL 18.** GitHub's `ubuntu-latest` moved to
  26.04, whose stock `pg_dump` is 18. Against the old `postgres:16` service every
  dump carried `SET transaction_timeout`, which 16 refuses. Server and client are
  a matched pair again in all three workflows.

### Fixed

- **A restore that failed after its migrations committed rolled nothing back.**
  The table-count floor (step 10), the empty-TVIEW check (step 10.4) and the
  service start (step 11) raised without the number of migrations applied. The
  deployer saw zero and skipped the database rollback, with or without a
  template, then restarted the previous code on the migrated schema. Those
  failures now carry the count, and the rollback runs (#481).

### Upgrade note

**⚠️ `create_template: true` now means `restore.template: auto`.** A run whose
pending migrations can all be undone by their downs no longer copies the
database, and a failure rolls back with `migrate down`. To keep the copy on every
run, set `restore.template: always`. Configurations without `create_template`
are unchanged: no template.

**⚠️ A failure at steps 10–11 now rolls the database back.** It used to leave the
migrations applied and restart the previous code on them. Now the run rolls back
onto the template or with `migrate down`. A down that fails reports
`rollback_failed`.

## [0.90.0] - 2026-10-22

### Changed

- **Template copies use `STRATEGY = FILE_COPY`**
  ([#479](https://github.com/fraiseql/fraisier/issues/479)): a restore's rollback
  template (step 8), the rollback from it, rebuild's snapshot and `fraisier db
  reset`. PostgreSQL 15+ copies a template with `WAL_LOG` by default, writing the
  whole database through WAL: on a 98 GB staging restore that copy took 1,666 s
  with 173 checkpoints, a third of the run, with the service stopped. Measured on
  PostgreSQL 17 at 3.7 GB, `FILE_COPY` is 3× faster and writes 5 kB of WAL instead
  of 3.7 GB. New keys `restore.template_strategy` (the restore's template and its
  rollback) and `database.template_strategy` (rebuild and `db reset`) take
  `file_copy` (default) or `wal_log`; `wal_log` runs the old `createdb -T`. Below
  PostgreSQL 15 the strategy is omitted, decided on the connection that copies. See
  "Template copies" in `docs/deployment-guide.md`.
- **ruff 0.17.1** in both the pre-commit hook and `uv.lock`
  ([#478](https://github.com/fraiseql/fraisier/pull/478) moved only the hook, which
  `tests/test_ruff_pin.py` refuses). No code change: both ruff gates are clean.
- **`fraiseql-confiture` 1.39 (`>=1.39.0,<1.40`).** Nothing fraisier reads
  changed in 1.38.0 or 1.39.0: `seed drift`, `build_003`'s extension handling and
  `--require-complete`'s exit 2 belong to commands fraisier does not run, and
  pglast 8.7's fewer parentheses reach only generated SQL and the `parser` key.
  Measured on the published wheels, 1.37.0 against 1.39.0 on pg_tviews beta.32:
  the 44 drift-gate scenarios give the same verdicts and exit codes, and
  `--exit-codes-json` is unchanged. confiture still needs pg_tviews 0.1.0-beta.30
  or later.
- **CI's `tviews` leg runs pg_tviews 0.1.0-beta.32** (the commit of its signed
  tag, `778346fb`). beta.31 and beta.32 change no read contract (catalog revision
  9); beta.32 drops `publish_skipped` from `pg_tviews_queue_stats()`, which
  fraisier never read. beta.32 refills a TVIEW restored without its rows on the
  first write that reaches it. Reads before that write still see no rows, so the
  refill fraisier's restore runs after a lean dump (`tview_data: exclude`) stays,
  and a test now holds both halves on beta.30 and beta.32.

### Upgrade note

**⚠️ fraisier now requires `fraiseql-confiture` 1.39.** An environment pinned
to confiture 1.37 or 1.38 must upgrade it together with fraisier. pg_tviews
stays at 0.1.0-beta.30 or later.

**⚠️ Template copies now default to `FILE_COPY`.** No host action is needed.
`FILE_COPY` checkpoints before and after the copy, flushing every dirty buffer in
the cluster, where `WAL_LOG` streams the copy through WAL instead. On a busy shared
cluster, or for a template of a few MB, `WAL_LOG` can be the cheaper copy: set
`restore.template_strategy: wal_log` (restore) or `database.template_strategy:
wal_log` (rebuild, `db reset`) to keep the old `createdb -T`.

## [0.89.0] - 2026-10-16

### Changed

- **`fraiseql-confiture` 1.37 (`>=1.37.0,<1.38`), which needs pg_tviews
  0.1.0-beta.30.** confiture reads pg_tviews' read contract 2 (confiture #714) and
  refuses an older pg_tviews with `CONFIG_014`. A TVIEW is LOGGED by default under
  contract 2, so the drift gate reads a tree that pins nothing as LOGGED: a tree
  that pins LOGGED is no longer a `tview_option_mismatch` warning, and one that pins
  UNLOGGED against a TVIEW built at the default now is. An option the model does not
  compare (`data_gin_index`, `group_keys`, …) is never drift. Measured on the
  published wheels, 1.36.1 against beta.27 and 1.37.0 against beta.30: the other 42
  drift-gate scenarios give the same verdicts, and `--exit-codes-json` is unchanged.
- **fraisier reads only pg_tviews' read contract 2**
  ([#461](https://github.com/fraiseql/fraisier/issues/461)), the only one confiture
  1.37 reads. A pg_tviews on contract 1 is refused as outdated, with "upgrade it to
  0.1.0-beta.30 together with confiture", then `ALTER EXTENSION pg_tviews UPDATE`
  and `pg_tviews_reregister_all()`; one past contract 2 is refused with "upgrade
  fraisier". `fraisier db tviews status` composes `tview` from contract 2's
  `schema` and `name` profile columns, so the table and `--json` keep naming each
  TVIEW. The TVIEW rebuild (#472) and `tview_data: exclude` (#471) run on contract
  2 instead of being skipped or refused as outdated. A pg_dump restore refills only
  the UNLOGGED TVIEWs a dump without pg_tviews' validity table resets, not every one
  as the 0.88.0 notes say: a LOGGED TVIEW keeps its rows and has no validity row to
  lose (measured on the beta.28 build). See "TVIEWs after a restore or a failover"
  in `docs/deployment-guide.md`.
- **CI's `tviews` leg runs pg_tviews 0.1.0-beta.30** (the commit of its signed tag,
  `9e0d70b4`), the release confiture 1.37 requires.

### Upgrade note

**⚠️ Upgrade pg_tviews to 0.1.0-beta.30 and fraisier together, out of band.**
fraisier and confiture 1.37 read only contract 2, and fraisier 0.88.0 with
confiture 1.36 reads only contract 1, so neither half works alone. On a beta.27 or
older host confiture refuses with `CONFIG_014`: the drift gate fails every deploy
of a TVIEW project after its migrations ran, and `migrate up` refuses a migration
that creates or drops a TVIEW, so a migration cannot do the upgrade. fraisier's own
TVIEW checks refuse the host too. On each database, as a superuser, run
`ALTER EXTENSION pg_tviews UPDATE`, then `SELECT * FROM
tviews.pg_tviews_reregister_all()` once (confiture's `CONFIG_014` hint), and upgrade
fraisier in the same change. `fraisier doctor`'s `pg_tviews_contract` says whether a
host is ready. A project migration that calls pg_tviews directly must speak
contract 2: the name parameter is `tview` (it was `tview_name`), and
`pg_tviews_create_aggregate()` is gone (`pg_tviews_create()` with `group_keys`).

## [0.88.0] - 2026-10-16

### Added

- **`escalate` accepts `view_definition_mismatch` and `object_definition_mismatch`**
  (confiture 1.36). The first is a view or materialized view whose query the database
  holds otherwise. confiture reports it only on a scratch server (`scratch_url` in the
  environment YAML), so the gate refuses to escalate it without one rather than run
  a check that cannot fire. The second is a redefined domain, type, policy or rule,
  reported with or without a scratch server.

- **`tview_data: exclude` leaves TVIEW rows out of a dump**
  ([#471](https://github.com/fraiseql/fraisier/issues/471)). It is opt-in, on the
  top-level `backup:` block (`fraisier backup run`) and on
  `database.pre_migrate_dump`; the default is `keep`.
  - The TVIEWs come from pg_tviews' registry and go to `pg_dump` as quoted
    `--exclude-table-data` patterns.
  - The archive is checked for each TVIEW without its rows.
  - The file is named `…_lean` and size-checked against lean dumps only.
  - fraisier's restore refills every TVIEW from its view when the archive left
    them out (`pg_tviews_rebuild_all(only_empty => false)`), because
    `only_empty` skips a LOGGED TVIEW and, on pg_tviews beta.29, an excluded
    UNLOGGED one.
  - The dump is about half the size (measured). From beta.29 the price is a
    full refill on restore, which a full dump avoids.
  - ⚠️ A lean dump restored with plain `pg_restore` leaves the TVIEWs empty until
    `fraisier db tviews rebuild --all`.

### Changed

- **`fraiseql-confiture` 1.36 (`>=1.36.1,<1.37`), which needs pg_tviews
  0.1.0-beta.27.** The drift gate compares the indexes a DDL tree writes on a TVIEW:
  a lost unique one is `missing_index` graded `critical`, a lost plain one a warning.
  A tree index named like one pg_tviews created on that TVIEW is refused with
  `DIFFER_410`. With a `scratch_url`, a materialized view whose query drifted is now
  `view_definition_mismatch` and its indexes are compared. A failed migration exits 1
  instead of 3 (confiture#727), which changes the class fraisier logs for it from
  `db_unreachable` to `internal_error`.
- **`fraiseql-confiture` 1.35 (`>=1.35.0,<1.36`).** The post-migrate drift gate now
  fails on a lost **unique** index: one the database no longer has, one it holds
  INVALID (a failed `CREATE INDEX CONCURRENTLY`), and one on a materialized view.
  Each is `missing_index` graded `critical`. A plain index stays a `warning`; on a
  materialized view it is newly reported, since 1.34 compared no matview index.
- **ruff 0.17.0, and the lock cannot drift from CI's ruff again**
  ([#404](https://github.com/fraiseql/fraisier/pull/404)). CI lints with the
  `ruff-pre-commit` rev (#361), and `uv run ruff` with `uv.lock`; the autoupdate
  moves only the first. Both are now on 0.17.0, and `tests/test_ruff_pin.py`
  fails when they disagree, so the next autoupdate has to bump the lock with it.
  0.17.0 needs no code change: `ruff check` and `ruff format --check` are clean.
- **CI runs the TVIEW tests** ([#476](https://github.com/fraiseql/fraisier/issues/476)).
  They skipped on every CI run because no CI server carried pg_tviews, so each
  TVIEW claim rested on a local run. A `tviews` leg in `quality-gate.yml` builds
  pg_tviews at a pinned commit (`ci/pg-tviews/Dockerfile`, confiture's build,
  beta.27) and runs every test using `pg_tviews_target` (`-m tviews`, the mark
  derived from the fixture). `FRAISIER_TEST_PG_TVIEWS=1` turns a TVIEW skip there
  into a failure, and the Quality Gate waits on the leg.

### Fixed

- **A migration the backup already applied no longer fails the migration
  preflight.** Both the deploy preflight and `fraisier db preflight` pass confiture's
  `--scope pending` (1.35), so its static checks judge only what the ledger has not
  applied. Before, an applied migration without a `.down.sql` was an
  error-severity `PFLIGHT_MISSING_DOWN` that failed every deploy, and an applied
  non-transactional one was reported as skipped. A backup whose ledger sits in a
  schema off the `search_path` used to look unmanaged, so every migration was
  replayed against a schema that already held them. It is now refused with
  `CONFIG_015`, which names where the ledger is; set `migration.tracking_table` to
  that name in the fraise's confiture config. A preflight that confiture refuses
  now reads as its code, message and remedy instead of a raw JSON envelope.

- **A migration preflight counts a migration once, however many errors it has**
  ([fraiseql/confiture#722](https://github.com/fraiseql/confiture/issues/722)). From
  confiture 1.36.0, a pending migration with no `.down.sql` comes
  back as both `PFLIGHT_MISSING_DOWN` and `PFLIGHT_REPLAY_FAILED`, where 1.35 aborted
  the whole preflight with a mislabelled `CONFIG_006`. fraisier made one failed check
  per issue, so that migration read as two failures ("2 of N would fail"). Each failed
  migration is now one check, with its errors joined by `; `.

- **TVIEW rebuild advice matches pg_tviews 0.1.0-beta.27**
  ([#460](https://github.com/fraiseql/fraisier/issues/460)). beta.27 rebuilds, reads
  and counts each TVIEW as its owner, and `only_empty` refills only the TVIEWs
  PostgreSQL reset (measured). So:
  - A `42501` from the rebuild with `EXECUTE` granted is the TVIEW owner's, and a
    superuser gets it too. The message used to say "run the rebuild as a superuser",
    and now it blames the owner.
  - The #460 refusal no longer asks for `SELECT` on every TVIEW, which the role does
    not need.
  - `fraisier db tviews rebuild` without `--all` does nothing for a TVIEW that is
    merely empty (LOGGED, or emptied by hand). Its "nothing to rebuild" line said "no
    TVIEW was empty" right after `status` reported one. It now says no TVIEW was
    reset and points at `--all`, and so do `status` and the deploy gate's refusal.
  - On pg_tviews beta.27 and beta.28 a pg_dump restore leaves out the validity
    table, so it refills every TVIEW: one full pass over the backing views, not the
    single query `docs/deployment-guide.md` promised. (From beta.29 the validity
    travels with the dump, and a plain restore refills nothing.) The restore logs
    `pg_tviews: rebuilt N reset TVIEW(s)`, which used to read "empty".
- **The TVIEW rebuild reads pg_tviews beta.29's result**
  ([#472](https://github.com/fraiseql/fraisier/issues/472)). beta.29 renames
  `pg_tviews_rebuild_all`'s `rows` column to `rows_inserted`, and
  `SELECT entity, rows` would fail there with `column "rows" does not exist`.
  fraisier now reads the result by column name and accepts either. A result with
  neither column is refused with the columns it got. This has no effect yet: this
  release reads only pg_tviews' contract 1, which beta.28 and later do not offer.
  It is in place for the contract-2 support that follows.

### Upgrade note

**⚠️ Deploys that passed the drift gate can now fail it.** A database that lost a
unique index its DDL declares, or holds one INVALID, fails the gate after the
migrations ran. Rebuild the index (`REINDEX INDEX CONCURRENTLY` for an INVALID
one) before upgrading. Separately, a DDL tree that creates an index on a relation
it does not declare is no longer an `extra_table` warning: confiture refuses it
with `DIFFER_406`, exit 5, so the gate reports that it could not run. A tree that
declares the relation only after the index is refused the same way. Compose the file that creates the relation into the
environment's `include_dirs`, and give the index's directory a higher `order:`.
Listing it later is not enough, because `include_dirs` builds by `order`, then by
path. See "An index on a relation the tree does not declare" in
`docs/deployment-guide.md`.

**⚠️ Upgrade pg_tviews to 0.1.0-beta.27 first, out of band.** confiture 1.36 refuses
an older one with `CONFIG_014` in `fraisier doctor` (`pg_tviews_contract`), the
migration preflight, the drift gate, and `migrate up` of a migration that creates or
drops a TVIEW, before anything is applied. So a migration cannot do the upgrade.
Run `ALTER EXTENSION pg_tviews UPDATE` on each database before deploying. The gate
can then fail on a unique index lost from a TVIEW, or stop with `DIFFER_410` on a
tree index that takes a name pg_tviews owns (rename it). With `scratch_url` set,
a TVIEW tree needs a scratch server that has pg_tviews installed; one without it
is refused with `CONFIG_014`. See "Redefined views and objects" in
`docs/deployment-guide.md`. beta.27 also stops granting `pg_tviews_rebuild_all` to
`PUBLIC`, and every restore runs it: grant `EXECUTE` on it to each role that restores
(a pgBackRest restore refuses before stopping anything and names the `GRANT`; a
dump restore fails at its `tview_rebuild` step, after the database was replaced).

## [0.87.0] - 2026-10-11

### Changed

- **`fraiseql-confiture` 1.34 (`>=1.34.0,<1.35`).** confiture now reads a TVIEW's
  `time_refresh` and `function_reads`. A mismatch on either is the existing
  `tview_option_mismatch` warning, so no drift kind or severity changes.
- **`fraisier doctor`'s `pg_tviews_contract` asks confiture.** It calls
  `confiture.platform.require_supported_pg_tviews_on` on its own connection, so it
  fails exactly where the drift gate would refuse. An unreachable database is
  still a skip. The detail and fix hint are confiture's own.

### Fixed

- **A restore no longer finds out after the fact that it cannot rebuild TVIEWs**
  ([#460](https://github.com/fraiseql/fraisier/issues/460)). From pg_tviews
  0.1.0-beta.27, `pg_tviews_rebuild_all` is not executable by `PUBLIC`, and the
  post-restore rebuild runs as `admin_url`'s role. A pgBackRest restore now asks
  `has_function_privilege` while the cluster is still up, and refuses before anything
  is stopped. The refusal names the `GRANT EXECUTE ON FUNCTION … TO <role>` that fixes
  it. A `42501` from the rebuild itself (in either restore, or in
  `fraisier db tviews rebuild`) now names that grant too. When the function was
  allowed and a TVIEW was not, it says that instead of `pg_tviews_rebuild_all
  failed: …`. A pg_dump restore needs no grant: `CREATE EXTENSION pg_tviews` already
  requires its role to be a superuser. See "The role that rebuilds" in
  `docs/deployment-guide.md`.

### Upgrade note

**⚠️ Upgrade pg_tviews to 0.1.0-beta.26 before this release.** confiture 1.34
refuses an older pg_tviews with `CONFIG_014`. On such a host the post-migrate drift
gate fails every deploy of a TVIEW project, even one whose database matches its
DDL, after the migrations ran. Run `fraisier doctor` first: `pg_tviews_contract`
names each database to upgrade. Then install the package and run
`ALTER EXTENSION pg_tviews UPDATE` on each database as a superuser. A database
without pg_tviews is unaffected.

## [0.86.0] - 2026-10-11

### Security

- **The deploy user is no longer root-equivalent**
  ([#433](https://github.com/fraiseql/fraisier/issues/433)). ⚠️ One-time operator
  steps; see the upgrade note. Anyone who could land a commit on an auto-deployed
  branch could become root, and so could the deploy-user account. The root helpers
  ran from the deploy user's uv tool dir, the scaffold-install-helper ran a
  deploy-rendered `install.sh` as root, the unit-installer copied app units without
  reading them, and `service.user: root` produced a root app unit. Now:
  - The root helpers run a **root-owned copy of fraisier** under
    `/usr/local/lib/fraisier-root`, as `python -I -m fraisier.<helper>`. uv installs
    it with every path pinned under that directory and nothing inherited from the
    caller. Only `sudo fraisier-root-upgrade VERSION` changes it. A root-owned
    `/usr/local/bin/fraisier` link makes `sudo fraisier` run it. install.sh and
    `fraisier bootstrap` install it when it is missing.
  - The scaffold-install-helper **runs nothing a deploy rendered**. It reads the
    render as untrusted input and writes only the units the new **root policy**
    (`/etc/fraisier/<project>/root-policy.json`, written by an operator's
    `sudo fraisier scaffold-install`, and refused unless only root could have
    written it) lets a deploy rewrite. Each unit must pass a positive allowlist of
    directives: non-root `User=`/`Group=` from the policy, executables under the
    policy's prefixes, no `+`/`!` command, read paths and directories from the
    policy. Everything else root owns is the operator's: sudoers, nginx, sockets,
    users, directories and the helpers themselves. A deploy that would change one
    of them **stops**, and the deploy names what is pending. Nothing is written
    unless everything passes. Restarts the helper defers go on the deploy's own
    ledger, and a stopped install forgets the config hash, so the next deploy
    asks again.
  - The **unit-installer** applies the same allowlist, accepts only `.service` and
    `.timer`, and writes exactly the bytes it judged.
  - `sudo fraisier scaffold-install` renders as root, into a private directory.
    Before anything runs it shows a diff of every root-owned file and of the root
    policy, `--yes` included, and it writes the policy only after the install
    succeeds. Run as anyone but root it refuses, and `--output-dir` is refused.
  - Config validation refuses `service.user`/`service.group` of `root` or `0`, and
    `retain.user: root`, as defence in depth.
  - `fraisier doctor`: the new `root_unit_exec_trust` **fails** on any command that
    runs as root and executes something the deploy user can change. It judges the
    executable through its symlinks, its `#!` interpreter, every file of its venv (a
    `bin/python -m` command included), the base Python that the venv's `pyvenv.cfg`
    names, and every directory above each: each must be root-owned and writable
    only by root. It reads the effective unit from `systemctl show`, so a drop-in
    that clears `User=` or adds a `+` line counts; where systemd cannot answer, it
    reads the unit and its drop-ins under `/etc`, `/run` and `/usr/lib`. It also
    counts `+` and `!` lines in a unit with `User=`. The new `root_helper_version_skew`
    and `root_fraisier_command` checks report a root copy behind the deploy copy,
    and a `sudo fraisier` that would not run the root copy. `unit_entrypoints` also
    judges the root interpreter. ⚠️ `fraisier doctor` exits non-zero on every host
    until its operator steps have run.

  See [root helpers](docs/security.md#root-helpers).
- **No PEP 768 remote attach into a fraisier process**
  ([#436](https://github.com/fraiseql/fraisier/issues/436)). Python 3.14 lets anything
  allowed to ptrace a process inject code into it while it runs. Every unit fraisier
  renders now sets `Environment=PYTHON_DISABLE_REMOTE_DEBUG=1`: the webhook, deploy and
  timer units, every root helper, and the app unit, where it comes before
  `service.environment` so a value there overrides it. The FreeBSD rc.d script exports
  it too. Importing fraisier sets it for the processes fraisier starts (`confiture`,
  `uv`) unless it is already set. CPython disables the attach for any value, empty
  included, so it is lifted with `UnsetEnvironment=`, not with an empty value; see
  [host hardening](docs/security.md#host-hardening).

### Changed

- **`fraiseql-confiture` 1.33 (`>=1.33.0,<1.34`).** 1.31 is the first confiture that
  reads pg_tviews 0.1.0-beta.25, where a TVIEW's backing view is the one `tviews.registry`
  names (`tviews.<schema>__tv_<entity>`) and an application `v_<entity>` view is an
  ordinary view of the tree. 1.32 changes nothing fraisier reads. 1.33 models PostgreSQL
  18's `NULLS NOT DISTINCT`, `NOT ENFORCED`, temporal keys and `NOT NULL … NOT VALID`, so
  the drift gate sees them; an unvalidated `NOT NULL` no longer reports a spurious
  `nullable_mismatch` warning.
- **The empty-TVIEW probe skips a TVIEW it is not allowed to read, and says so.** When the
  connecting role gets `permission denied` (SQLSTATE 42501) reading a TVIEW or its backing
  view, `find_empty_tviews` logs one warning naming the TVIEW, its view and the grant
  that fixes it, skips that TVIEW, and still checks the rest. Before, it raised and stopped
  the deploy. Any other error still propagates. The grant names the connecting
  role (`current_user`), so it can be pasted as it stands.
- **Under `on_empty: fail`, a TVIEW the probe cannot read stops the gate**, like an empty
  one, naming it and the `GRANT` that fixes it. That holds for a gate the project declared
  and for the restore probe; a gate nobody wrote, and `on_empty: warn`, keep the warning.
  With pg_tviews 0.1.0-beta.25 a role that can read `tv_<entity>` can read its backing
  view, so this fires only for a role with no `SELECT` on the TVIEW itself.

### Fixed

- **Doctor's `confiture_version` hint names the package fraisier depends on**
  ([#454](https://github.com/fraiseql/fraisier/issues/454)). It said `pip install
  confiture`, and on PyPI `confiture` is an unrelated configuration parser whose own
  top-level `confiture` module collides with the one fraisier imports. The hint and
  [the check table](docs/doctor.md) now expose the binary from fraisier's own tool venv,
  at the version fraisier pins: `uv tool install --force --python 3.14
  fraisier==<version> --with-executables-from fraiseql-confiture`.
- **Doctor judges a drift gate only for a fraise that migrates**
  ([#429](https://github.com/fraiseql/fraisier/issues/429)). `post_migrate_check` defaults
  to on, so `post_migrate_check_buildable`, `_alter_safe` and `_names_conform` evaluated
  it for every fraise: scheduled and backup fraises, which never migrate, were a permanent
  `confiture build --env cannot resolve` warning. A fraise migrates when it is an `api`
  with a `database:` block, exactly when `APIDeployer` runs its migration step; a test
  holds doctor and the deployer to that one definition. An `api` with a `database:` block
  and no `post_migrate_check` block is still judged. The pre-migrate-dump prune timer and
  `pre_migrate_dump_writable` follow the same rule: no timer for a dump no deploy writes.
- **The scaffold renders the app unit only for a fraise that serves**
  ([#432](https://github.com/fraiseql/fraisier/issues/432)). `core/service.j2`, which falls
  back to uvicorn on `0.0.0.0:8000`, was rendered for every fraise, scheduled and backup
  ones included. A fraise serves when it is an `api`, or declares what to run: a
  `service:` block, or a legacy `exec_command`. The same rule now decides what
  `fraisier setup` copies and enables, which units the systemctl-helper may act on, and
  the install script's `WatchdogSec` sweep. A scheduled fraise with a flat
  `systemd_service:` (no `jobs:`) no longer has a uvicorn unit rendered under the name
  of the service its timer starts. A scheduled fraise with a fraise-level `exec_command`
  now has its rendered app unit in the systemctl-helper allowlist, which it had been
  missing.
- **`fraisier sync` no longer duplicates a block that source moved after promoting it**
  ([#430](https://github.com/fraiseql/fraisier/issues/430)). Sync PRs are squash-merged,
  so the pre-merge's base is the original fork point. Against it, target's promoted copy
  and source's move are two unrelated edits, and git kept both, cleanly and with exit
  0: the block appeared twice. The pass that already restores a source-side revert
  (v0.50.0) acted only when the merge took target's copy whole. It now acts whenever the
  merged file is not source's, provided target's copy is one source once had, and takes
  source's file (`Auto-resolved (took dev; the merge blended staging's stale copy into
  it)`). A file whose target copy target authored keeps the three-way result and is
  named in a warning, which before was printed only when the merge took target's copy
  whole. After the pre-merge commit, sync now lists every file that still differs from
  source, under `only on <target>`, `<target>'s own changes` and `deleted on <target>`.
  Fraisier-owned files are left out of that list. It only warns; the exit code and the
  PR are unchanged.

  Known limitations:
  - A file that target ever edited itself is still merged three-way, so a block moved
    in it can still be duplicated. Sync names that file twice, in the warning and in the
    residual list, but does not fix it.
  - A target hotfix that put back an *earlier* source version of a file is now replaced
    by source's current file, with a warning naming it (`<target> restored an earlier
    <source> version of <path>`). Re-apply such a hotfix on source. Before, the merge
    silently produced a blend: it kept what the hotfix added and dropped what it
    restored, which matched neither the hotfix nor source.
- **`fraisier setup` installs the app unit the scaffold wrote**
  ([#446](https://github.com/fraiseql/fraisier/issues/446)). Setup copied the app unit from
  `{project}_{fraise}_{env}.service` whatever the config said, but the scaffold writes it
  under `systemd_service` or `service.service_name` when either is set, so the copy named a
  file that did not exist. With `service.service_name`, the installed name and the
  `systemctl enable` ignored it too. The copy, the destination and the enable now use the
  name the scaffold, the systemctl-helper allowlist and the deployer already use.
- **A scheduled or backup fraise's timer reaches the systemctl-helper allowlist**
  ([#447](https://github.com/fraiseql/fraisier/issues/447)). The allowlist took timers only
  from `jobs.*` of a `type: scheduled` fraise. A deploy of a fraise with an env-level
  `systemd_timer:` (no `jobs:`) therefore failed at `enable <timer>`, with advice to
  upgrade the helper that changed nothing. The allowlist now takes `systemd_service` and
  `systemd_timer` at env level and in each job, for both `scheduled` and `backup`, which
  are the two types that deploy through the timer.
- **The shipped example configs validate, and a broken environment is reported once**
  ([#448](https://github.com/fraiseql/fraisier/issues/448)). `fraises.example.yaml` and
  `examples/django-celery-postgres` failed `fraisier validate`: rebuild and restore envs
  without `database.admin_url`, jobs-shaped fraises without `app_path`, and an ETL
  `notifications:` block naming script paths, which crashed its deployer when it was
  built. A test now validates every example and builds each of its deployers. Separately,
  `required_fields` and `missing_health_check` read an environment that failed its own
  validation as empty, so one missing `admin_url` also reported a "missing `app_path`"
  that was set. They now skip it, and the validation error stands alone.
- **`fraisier logs --service app` on a fraise that serves nothing says so**
  ([#449](https://github.com/fraiseql/fraisier/issues/449)). It tailed an app unit the
  scaffold no longer renders for scheduled, backup and etl fraises, printed nothing and
  exited 0. It now exits 1, prints a `journalctl -u` line for each `systemd_service` the
  fraise declares, and points at `--service deploy`.
- **fraisier runs the confiture it pins, not whichever one PATH finds**
  ([#456](https://github.com/fraiseql/fraisier/issues/456)). The post-migrate drift gate,
  `fraisier db migrate` and doctor's `confiture_version` ran a bare `confiture`. A host
  bootstrapped with `uv tool install fraisier` puts no `confiture` on PATH: the one fraisier
  depends on sits in the tool venv. So these either found nothing or ran a version fraisier
  never audited. They now run the `confiture` next to fraisier's interpreter, as preflight
  already did (#190), and fall back to PATH with a warning only when the venv has none. On
  a host where PATH held a different confiture, the gate now runs the pinned version, and
  its verdict can change accordingly.
- **Doctor's `fraisier_version` hint reinstalls fraisier the way hosts install it**
  ([#457](https://github.com/fraiseql/fraisier/issues/457)). It said `pip install
  --force-reinstall fraisier`, but hosts run fraisier from a `uv tool` venv, which has no
  `pip`, and a `pip` on PATH repairs some other environment. The hint and
  [the check table](docs/doctor.md) now give bootstrap's form: `uv tool install --force
  --python 3.14 fraisier==<version>`.

### Added

- **`fraisier doctor` `remote_debug_disabled`** warns about any installed unit that runs a
  fraisier binary, or a serving fraise's app unit, whose venv is on Python 3.14 and which
  would still accept a remote attach. It reads the effective environment: the unit, its
  `.d/*.conf` drop-ins in order, `EnvironmentFile=` and `UnsetEnvironment=`. It names the
  drop-in that lifted the opt-out. Below 3.14 it skips.
- **`fraisier doctor` `stale_app_units`** names each app unit still installed for a fraise
  that does not serve, says whether it is enabled, and prints the `systemctl disable
  --now`, `rm` and `daemon-reload` lines that remove it. It counts a unit only if it still
  carries the `Description=` line fraisier's app-unit template writes, so a scheduled
  fraise's own unit of the same name is left alone. Nothing is removed automatically.

### Upgrade note

**⚠️ #433: one-time operator steps on every host, before relying on a deploy.**
The root helpers now run a root-owned copy of fraisier that no deploy changes. A host
upgraded only through the webhook's self-upgrade still runs the root helpers from the
deploy user's copy, and `fraisier doctor` **fails** `root_unit_exec_trust` there. On
each host, after the deploy user's copy is on 0.86.0:

    sudo fraisier scaffold-install

It renders as root, shows a diff of every root-owned file and of the root policy, and
asks before writing; `--yes` skips the question, not the diff. On its first run it
installs the root copy under `/usr/local/lib/fraisier-root` (with its own `uv`) and the
root-owned `/usr/local/bin/fraisier` link, re-points the root helper units at it, and
writes `/etc/fraisier/<project>/root-policy.json`. Read the diff: the config it renders is
one a commit author chose. Then `fraisier doctor` should pass `root_unit_exec_trust`,
`root_helper_version_skew` and `root_fraisier_command`.

From then on:
- **Every fraisier upgrade needs `sudo fraisier-root-upgrade VERSION`** on each host. The
  webhook's self-upgrade changes only the deploy user's copy; doctor reports the gap as
  `root_helper_version_skew`. See [self-upgrade](docs/operations/self-upgrade.md).
- **A deploy that would change something root owns stops**, and names what is pending:
  sudoers (so **any `install.command` change**), every nginx file, sockets, users,
  directories, the root helpers, and any unit outside the root policy. Run
  `sudo fraisier scaffold-install` to apply it, then deploy again.
- **`fraisier validate` refuses** `service.user`/`service.group` of `root` or `0`, and
  `retain.user: root`. A config that sets one stops validating; give the unit or the
  corpus a non-root owner.

**The same run applies the rest of this release.** An upgrade alone does not
re-render: the config watcher hashes `fraises.yaml` and the template directory, not
fraisier's version. This release changes the systemctl-helper's allowlist and adds a
line to every unit, root helpers included, and only that `sudo fraisier
scaffold-install` installs them. Until it runs, `fraisier doctor` warns
`remote_debug_disabled` for every fraisier unit on that host (accurate: they still
accept a remote attach), and a deploy of a fraise with an env-level `systemd_timer:` or
a backup job's timer still fails at `enable <timer>` (#447).

**Orphaned app units.** Hosts scaffolded before this release carry an app unit for
every scheduled, backup and etl fraise, and `fraisier setup` enabled each one. Nothing
renders them any more, so nothing tracks them, and an enabled one starts uvicorn on port
8000 at boot. Run `fraisier doctor --check stale_app_units` on each host: it lists them,
says which are enabled, and prints the commands that remove them.

**⚠️ A deploy that passed can fail on a constraint the database holds differently.**
On PostgreSQL 18, a key the DDL declares `NULLS NOT DISTINCT`, `NOT ENFORCED` or temporal
(`WITHOUT OVERLAPS`/`PERIOD`) that the database holds otherwise, or the reverse, is now
`constraint_mismatch` (critical), and the post-migrate gate fails the deploy. The
database really does differ from the DDL; before 1.33 the gate could not see it.
Bring the database in line with a migration, or the DDL in line with the database.
A database built from its own DDL reports nothing.

**One drift-gate finding is new, as a warning.** A TVIEW whose DDL pins
`uncascaded_policy` (`pg_tviews_create_or_replace(…, options => '{"uncascaded_policy": …}')`)
while the database holds another value is now reported as `tview_option_mismatch`
(`warning`); the deploy passes. A project that lists `tview_option_mismatch` under
`post_migrate_check.escalate` fails on it. A TVIEW that declares no policy reports
nothing. Measured against pg_tviews beta.25 on confiture 1.30.0 through 1.33.0.

**pg_tviews 0.1.0-beta.25 and roles with custom ACLs.** The backing view moves from
`<schema>.v_<entity>` to `tviews.<schema>__tv_<entity>` and takes the `SELECT` grants of its
TVIEW's table. A role that read the old view only through a grant on the *view*, and has no
`SELECT` on `tv_<entity>`, loses that access. Grant it on the table:

    GRANT SELECT ON <schema>.tv_<entity> TO <role>;

To check which TVIEWs a role can no longer verify:

    SELECT r.schema, r.name, has_table_privilege('<role>', r.view, 'SELECT')
    FROM tviews.registry r;

Run `ALTER EXTENSION pg_tviews UPDATE` as a superuser first so the views are moved.

## [0.85.0] - 2026-10-06

**⚠️ Python 3.14 is the floor.** fraisier now requires Python 3.14 and
`fraiseql-confiture` 1.30 (`>=1.30.0,<1.31`), which declares the same floor and ships
the first cp314 wheels for Linux and macOS (manylinux_2_28 x86_64, macOS arm64) beside
Windows. A host on 3.11-3.13 stays on fraisier 0.84.x and confiture 1.29.x
([#435](https://github.com/fraiseql/fraisier/issues/435), fraiseql/confiture#598).

### Added

- **`post_migrate_check.extra_objects: declared | all`** (off by default, `declared`).
  `all` passes `--extra-objects all` to the live-drift check, so every stray schema,
  extension, domain, policy and the like is reported as a `warning` instead of only the
  kinds the DDL declares, as `info`.
- **`extra_object` is an `escalate` kind**, valid only with `extra_objects: all`: at the
  default confiture grades it `info`, which escalation never reads, so a config naming
  it without the opt-in is refused at load (and by the gate) rather than accepted and inert.
  The test payloads are wire bytes captured from confiture 1.30.0.
- **`fraisier doctor` `unit_interpreter`** warns when the venv behind an installed unit's
  `ExecStart=` binary was built on Python below 3.14: the host keeps serving, but
  self-upgrade is pinned to the running interpreter and cannot receive this release.
  `python_version` now fails below 3.14 and names the move.

### Changed

- `requires-python >=3.14`; classifiers, ruff `target-version` and every CI job
  (`quality-gate`, `python-version-matrix`, `publish`) are 3.14 only, pinned together by
  `tests/test_python_floor.py`. ruff's 3.14 target rewrites `except (A, B):` to
  `except A, B:` (PEP 758) and moves annotation-only imports under `TYPE_CHECKING`.
- The isolated-install guard (`tests/test_isolated_install.py` and the publish smoke
  test) builds a fresh 3.14 venv and installs with `--only-binary :all:`, so a dependency
  with no cp314 wheel fails the release instead of falling back to a source build that
  uv's cache hides afterwards.
- The FreeBSD bootstrap installs `python314` (it installed `python311`).

### Upgrade note

**Hosts move by hand.** Self-upgrade is pinned to the running interpreter and will
refuse this release on a 3.13 host, by design:

    uv tool install --force --python 3.14 fraisier==0.85.0

`fraisier doctor` (`unit_interpreter`) names every unit still on an older Python.

**confiture 1.30 changes, audited against what fraisier reads:**

- The import surface is unchanged (`tests/test_confiture_dependency_floor.py`), and 6399
  tests pass with the same 10 environment skips as on 0.84.3.
- Drift reports `missing_object` (**critical**) for a schema, extension, domain, policy,
  rule and the like that the model holds and the live database lost, so a deploy that
  passed with one missing now fails the gate.
- ⚠️ A confiture `backup_before_migrate` hook configured without `compression` now writes
  `<migration>.sql.zst` via `pg_dump` (zstd needs a `pg_dump` client 16 or newer) where it
  wrote `.sql.gz`. Set `compression: gzip` to keep the old suffix. `compress: true/false`
  still works and warns.
- PostgreSQL 16 is confiture's minimum; nothing refuses an older server.
- `DIFFER_404` is a new diff warning (exit 0) in confiture's exit-code table.

## [0.84.3] - 2026-10-04

**A self-upgrade the running Python cannot satisfy now stops before it installs
anything.** Since 0.84.2 the upgrade is pinned to the interpreter fraisier already
runs on. A release that needs a newer Python (confiture 1.30 and the fraisier release
after it declare `requires-python >=3.14`) therefore cannot install on a host still on
3.13, and a move between Pythons has to be a deliberate act
([#435](https://github.com/fraiseql/fraisier/issues/435)).

### Fixed

- Before `uv tool install --force`, the worker runs `uv pip install --dry-run`
  against the running interpreter. It changes nothing and reads the same index
  configuration. When the target cannot be resolved there (a `requires-python` it
  does not meet, a dependency with no wheel or no buildable source), the worker
  records the refusal with the command to move the host by hand, returns non-zero,
  and requests no restart. The installed fraisier is left exactly as it was.

### Upgrade note

This closes a narrower gap than it may sound. Measured against a target declaring
`requires-python >=3.14` on a 3.13 host, uv's own resolver already fails before it
removes anything, so 0.84.2 was not exposed to *that* case. The dry run adds the
failures uv only meets after resolving (a dependency that has to be built), and a
record that names the manual command instead of a bare resolver error.

A host moves to a newer Python by hand:
`uv tool install --force --python X.Y fraisier==VERSION`.

## [0.84.2] - 2026-10-04

**A self-upgrade no longer changes the interpreter fraisier runs on.** The webhook
self-upgrade ran `uv tool install --force fraisier==X` with no `--python`, so uv
picked the newest Python on the host. A newer interpreter arriving therefore moved
fraisier onto it at the next upgrade, and when a dependency (today
`fraiseql-confiture`, which has no Linux wheel for 3.14) could not install there, the
install failed after `--force` had already removed the tool
([#431](https://github.com/fraiseql/fraisier/issues/431)).

### Fixed

- The self-upgrade install passes `--python MAJOR.MINOR` of the interpreter the
  webhook is running on, so the tool venv stays on it. Moving to another Python is a
  deliberate `uv tool install --force --python X.Y fraisier==...` by hand.

### Upgrade note

The pin takes effect from the version that ships it: a host on 0.84.1 or earlier
runs the old argv for the upgrade that installs 0.84.2. On a host that has gained a
newer Python than the one fraisier runs on, set `UV_PYTHON=X.Y` for that one upgrade,
or install by hand with `--python`.

## [0.84.1] - 2026-10-02

**A fix for an isolated install that could not start.** 0.83.0 and 0.84.0 import
`packaging` without declaring it, so `uv tool install fraisier` — how every host
runs it — produced a CLI that failed on every command, and a webhook self-upgrade
that installed the new version, then crashed before deciding whether to restart
([#427](https://github.com/fraiseql/fraisier/issues/427)).

### ⚠️ Recovering a host already on 0.84.0

The webhook process keeps running the previous version from memory; only new
`fraisier` processes (timers, the CLI) fail. Bumping the pin to 0.84.1 lets the
next deploy's self-upgrade repair it. To repair by hand:
`uv tool install --force fraisier==0.84.1` as the deploy user, then restart the
webhook unit once no deploy is running.

### Fixed

- `packaging` is declared in `dependencies`.
- `fraisier-unit-installer` is declared in `[project.scripts]`. The development and
  staging unit-installer units ran it, but no install ever created it, so they
  failed 203/EXEC when triggered. A test now checks every binary a scaffold
  template runs against the declared console scripts.
- The self-upgrade's post-install check no longer trusts that an entrypoint which
  *exists* will *start*: it imports `fraisier.cli` and `fraisier.webhook` with the
  interpreter the entrypoint's shebang names, and refuses the restart (recording
  why) if that fails. A failure inside the probe itself is reported as a broken
  entrypoint instead of crashing the worker.

### Added

- `tests/test_isolated_install.py` (runs under `FRAISIER_INTEGRATION=1`) and a
  publish-workflow step install the built wheel alone and import every console
  script's start-up module.

## [0.84.0] - 2026-10-01

**Three open issues and a confiture minor, in one release.** A restore can now
come from pgBackRest instead of a `pg_dump` archive (#424); a restore rebuilds, and
a deploy refuses, a pg_tviews TVIEW that came back empty (#422); and the
pre-migrate dump corpus is pruned without waiting for a deploy (#420). All of it
adds to what a host runs; nothing is removed.

### ⚠️ Upgrade notes, in order

1. **Before installing:** upgrade pg_tviews to 0.1.0-beta.20 or later on every
   host that has a TVIEW project (confiture 1.29 requires read contract 1).
   `fraisier doctor` (`pg_tviews_contract`) checks it.
2. **After installing:** run `fraisier scaffold && sudo fraisier scaffold-install
   --yes` on each host. It installs the pre-migrate prune timer (#420) and, for any
   environment using `restore.source: pgbackrest`, the root helper (#424).
3. **Behaviour change:** a TVIEW that is empty while its backing view has rows now
   fails a deploy. `database.post_migrate_check.on_empty: warn` softens it.

### Changed

- **⚠️ Upgrade note: upgrade pg_tviews to 0.1.0-beta.20 or later on every host
  _before_ installing this fraisier.** confiture 1.29 refuses an older pg_tviews
  with `CONFIG_014` wherever it reads TVIEWs live, and the drift gate is on by
  default, so every deploy of a TVIEW project would fail its gate — after the
  migrations ran. `pg_extension.extversion` reads `0.1.0` on every beta and cannot
  tell the versions apart; `fraisier doctor` now asks `tviews.contract_version()`
  (see Added). Projects without pg_tviews are unaffected.
- confiture cap `>=1.26.0,<1.27` → `>=1.29.0,<1.30` ([#425](https://github.com/fraiseql/fraisier/issues/425)).
  Measured on the published artifact: the 1.26 probe's five scenarios return the
  same verdicts on 1.29.0, and the built schema is byte-identical.
- `escalate` accepts `tview_option_mismatch`: a TVIEW whose tree pins `logged` or
  `fillfactor` and whose live table holds something else is graded `warning` by
  confiture, so it passed the gate unasked. `missing_tview` is already critical;
  `extra_tview` is not reported.

### Added

- **`restore.source: pgbackrest` — refresh staging from production's pgBackRest
  backup** ([#424](https://github.com/fraiseql/fraisier/issues/424)). A `--delta`
  physical restore of a dedicated staging cluster replaces the nightly `pg_dump`
  restore, rewriting only the files that changed and making the refresh a daily
  restore test of the disaster-recovery backup. `dump` stays the default and
  nothing changes for an existing config. The strategy's destructive phase is now a
  `RestoreSource`; a pgBackRest refresh runs the identical post-restore chain
  (ownership, the pg_tviews rebuild, template, `migrate up`, floor, receipt) under
  the same deployment lock. It **fails closed**: `archive_mode` must be `off` as
  the server runs, `restore_command` / `primary_conninfo` are reset and read back,
  no `recovery.signal` may remain — and any failure after the cluster was stopped
  stops it again and leaves the service stopped (the CLI and a failed deploy do not
  restart it). The log reports the backup label, its stop time, the files
  rewritten and the duration of each phase; the receipt names
  `pgbackrest:<stanza>/<label>`. The config loader refuses a cluster shared with
  another environment. **Needs a root helper per fraise and environment**
  (`fraisier-pgbackrest-helper`: its request names an operation and nothing else; its
  stanza, repository, cluster and target are baked into its unit by `scaffold`; and,
  on its own authority, it refuses any cluster whose configuration archives into its
  stanza — the production cluster — as well as a root-owned or running cluster).
  `admin_url` must reach the cluster being restored, which is verified before
  anything is stopped. **Host action:**
  `fraisier scaffold && sudo fraisier scaffold-install --yes`. A physical restore is
  cluster-scoped and carries production's **roles and password hashes** across.
  Debian-style clusters only. Tested against real pgBackRest 2.59.2 and two
  PostgreSQL 18 clusters in Docker; not yet exercised under a real systemd.
- **The pre-migrate dump corpus is pruned without a deploy**
  ([#420](https://github.com/fraiseql/fraisier/issues/420)). `retention_hours` and
  `keep_last` were applied only inside a deploy, so a quiet week left the whole
  corpus on disk. `fraisier backup prune --pre-migrate FRAISE -e ENV [--dry-run]
  [--json]` applies them through the very call the dump gate makes
  (`prune_pre_migrate_corpus`, with `keep_minimum=1` fixed: the newest dump is
  never pruned), under the deployment lock, skipping when a deploy holds it. A
  gate with no rule makes it exit 1, not 0. `scaffold` renders a
  `…-pre-migrate-prune.{service,timer}` pair per fraise and environment whose gate
  is enabled and has a rule (`prune_schedule`, default `daily`), gated by
  `_scope_active`; `doctor`'s `backup_retention` reports it until it is installed.
  **Host action:** run `fraisier scaffold && sudo fraisier scaffold-install --yes`
  to install the timer. `retention_hours` is now validated (an integer >= 1).
- **A restore rebuilds, and a deploy refuses, an empty pg_tviews TVIEW**
  ([#422](https://github.com/fraiseql/fraisier/issues/422)). An UNLOGGED TVIEW is
  emptied by a crash-recovery start, a failover or a physical restore, and every
  count and every drift check still passes. After `pg_restore`, fraisier now calls
  `pg_tviews_rebuild_all(only_empty => true)` (logged, and on
  `RestoreResult.tviews_rebuilt`; a failure is `stage="tview_rebuild"` and the
  service is not started). After every migration, and before the service starts in
  `restore_migrate`, it reads each TVIEW and its backing view from
  `tviews.registry` and refuses one that is empty while its view has rows.
  `database.post_migrate_check.on_empty: fail | warn` (default `fail`) says what
  that costs; it follows `enabled`. Databases without pg_tviews are never asked.
- `fraisier db tviews status|rebuild FRAISE -e ENV` for the step after a failover,
  which fraisier does not drive: `status` reads `pg_tviews_profile()` (works on a
  standby; exits 0/1/3) and `rebuild [--all]` fills what is empty, on the primary,
  under the deployment lock.
- `fraisier doctor` check `pg_tviews_contract` (network): fails when a configured
  database has pg_tviews without read contract 1, skips when the extension is
  absent or the database unreachable.
- An integration test that a TVIEW restored through `restore_backup` still follows
  its base tables. It passes on confiture 1.26.0 and 1.29.0 alike: the restore half
  of #422 is a property of the host's pg_tviews, not of the confiture cap. It needs
  pg_tviews on the server and skips elsewhere, so CI does not run it.

## [0.83.0] - 2026-09-29

**Three changes to what a deploy does — two from confiture 1.26.0, one ours.**
A database that has lost or re-pointed a foreign key, a `CHECK`, a `UNIQUE` or a
primary key now **fails** a `post_migrate_check` gate that nobody reconfigured —
upstream regraded it critical, and the cap adopts that forward. A DDL tree whose
identifiers need quotes is now **refused** rather than compared, so a schema that
has never drifted can stop a deploy. And the gate itself is now **on by
default**, which is the fraisier half of the same argument: `on_critical: fail`
was already the opinionated default and it protected nobody, because it sat
behind `enabled: false`.

The second one is why this release is mostly about legibility. A gate that
refuses has to say so in words an operator can act on, and it has to say it
*before* the migrations are applied where that is possible at all — so the
refusal now carries confiture's own reason, `fraisier doctor` predicts it from
the built schema, and a refusal no longer reads like a naming nit when it is
the loss of every finding.

Closes [#412](https://github.com/fraiseql/fraisier/issues/412) — upstream fixed
it properly, which also retires the doctor check v0.82.0 added to work around it.

### Changed

- **⚠️ The schema-drift gate is on by default.** `database.post_migrate_check`
  now declines or tunes the gate rather than switching it on. `on_critical:
  fail` was already the opinionated default and was unreachable: it sat behind
  `enabled: false`, the scaffold emitted no block, and the example config had it
  commented out — so a project deployed with no drift gate and had to go and
  find one. Declining is one line:

  ```yaml
  database:
    post_migrate_check:
      enabled: false
  ```

  **An unrunnable gate costs different things depending on who asked for it.**
  The gate needs `confiture_config` to be a file `confiture build --env` can
  resolve, and the default value of that key — `confiture.yaml` — cannot satisfy
  it by construction. A project that predates this release therefore meets the
  gate without having chosen either, so a **defaulted** gate that cannot run
  reports loudly and the deploy continues. A gate the config **declares** fails
  closed, unchanged: writing `enabled: true` is what buys "stop me", and #262
  holds an operator to that however the gate failed.

  That is the one place fraisier proceeds past a verdict it could not reach, and
  it is narrow on purpose — only "could not run", and only for a gate nobody
  wrote. Real drift fails the deploy either way. `fraisier doctor` names the
  configuration problem as `post_migrate_check_buildable` beforehand.

- **⚠️ A lost or re-pointed constraint fails the gate, unasked**
  ([#412](https://github.com/fraiseql/fraisier/issues/412)). confiture 1.26.0
  grades `missing_constraint` and `constraint_mismatch` **critical**
  (confiture#506/#518) where every earlier version graded them `warning` and
  left `has_critical_drift` false. A deploy running `on_critical: fail` over a
  database missing a foreign key its DDL declares shipped yesterday and stops
  today.

  Measured on the published artifacts rather than read from the changelog —
  `.phases/2026-09-29-confiture-1-26-probe/driver10.py`, same tree, both
  versions:

  ```
  scenario           1.25.1                 1.26.0
  X_fk_dropped       warn, exit 0, passes   critical, exit 1, fails
  C_check_dropped    warn, exit 0, passes   critical, exit 1, fails
  Z_fk_repointed     warn, exit 0, passes   critical, exit 1, fails
  Y_index_dropped    warn, exit 0, passes   warn, exit 0, passes
  ```

  That is the outcome `on_critical: fail` was always asking for, and #412 was
  filed because it was not delivered.

- **⚠️ A DDL name that needs quotes refuses the live-drift comparison**
  (`DIFFER_403`, exit 5). confiture supports an identifier only as PostgreSQL
  writes it bare, and from 1.26.0 that is enforced wherever it compares or
  generates a schema — which includes the DDL side of `migrate validate
  --check-live-drift`, the command the gate runs. An ORM-shaped schema —
  `"createdAt"`, `"userName"` — does not drift; it becomes **ungradable**.
  Measured against a database applied verbatim from its own DDL, so with zero
  drift by construction: `passed=True exit=0` on 1.25.1, `passed=False exit=5`
  on 1.26.0.

  With `on_critical: fail` that is a failed deploy on a correct migration,
  found with the migrations already applied. `post_migrate_check_names_conform`
  below moves the discovery to doctor time; there is no opt-out flag, and a
  `confiture lint --baseline` absorbs `naming_003`/`naming_004` but not
  `DIFFER_403`.

- **The confiture pin caps on the minor: `>=1.26.0,<1.27`.** It was `<2`, so
  every user resolved the newest confiture on their next sync whatever fraisier
  shipped — which is how both changes above reached deploys with no fraisier
  release involved, four confiture versions in two days across v0.82.0, every
  audit retrospective. Adopting the next minor is now an edit someone makes on
  purpose.

  The pin comment's rationale is rewritten with it. It argued for `<2` on the
  strength of upstream's consumer contract tests, which pin symbols and call
  shapes — and therefore cannot see a **regrade**, which is exactly what
  1.26.0 was.

- **`escalate` swaps two kinds it could no longer promote for one it never
  could.** `missing_constraint` and `constraint_mismatch` leave
  `ESCALATABLE_KINDS`: confiture grades both critical now, so the gate stops on
  them by itself and naming one was a control that did nothing. `missing_index`
  takes their place — confiture has reported it as a warning since 1.0.1 but it
  was never listed, so `escalate: [missing_index]` was a validation error and
  **no** configuration could make a dropped index fail a deploy.

  A config naming a constraint kind is now a validation error, which says the
  true thing: that deploy already stops.

- **The confiture floor assertion is restated, not deleted.** It read "the
  declared range contains 1.0.0", which a cap on the minor cannot satisfy; it
  now reads "the declared floor is at or above the capability floor".
  `SCHEMA_QUALIFIED_DRIFT_FLOOR` stays, because it documents why 1.0.0 mattered.

### Added

- **`post_migrate_check_names_conform` predicts the refusal before the deploy
  meets it.** A doctor check that scans each enabled `live-drift` gate's **built**
  schema — not the DDL files, because the built schema is what confiture is
  handed, and a name can arrive from an included directory the tree does not
  obviously own. It names the first five offenders with a conforming rename
  each, plus a total, and calls out a dotted name's second failure: it is
  *misread* as `schema.name`, so whatever refers to it resolves somewhere else
  (`naming_003` rather than `naming_004`).

  Version-gated on 1.26.0 via the `confiture` binary on `PATH` — the gate shells
  out, so the binary is the thing that decides — and the gate is checked before
  the build, so a project on a confiture that still compares pays a `--version`
  rather than a whole build. Severity is `warn`.

  `build_expected_schema()` is extracted from the drift gate so the check and
  the gate cannot disagree about what "the built schema" means.

  ⚠️ This check dies the day `confiture build` starts refusing quote-requiring
  names too — it can only read a schema the build produced. That `build` exits
  0 on a tree live drift refuses is a contract confiture recorded upstream on
  2026-09-29, with a commitment to warn fraisier before changing it.

### Fixed

- **The gate reported the shape it could not parse instead of confiture's
  reason.** Under `--format json` confiture writes its error envelope to
  **stdout** and leaves stderr empty, and the no-verdict path appended stderr —
  so on a `DIFFER_403` the operator was handed "confiture's JSON report matches
  no known shape (keys: …)" while the column that caused it and the rename that
  fixes it sat unread. Measured on a captured failure: 573 bytes on stdout, **0
  on stderr**.

  This is v0.82.0's #414 lesson — `--format json` moves the error between
  streams — at the call site that fix did not reach; `_build_error` had done the
  right thing twenty lines away since #401. Both now read the envelope through
  the same helpers, with stderr kept as the fallback for a run that died before
  writing one.

- **⚠️ A `DIFFER_403` said nothing about the coverage it had just destroyed.**
  confiture refuses **before** it compares, so one quote-requiring identifier
  anywhere in the tree suppresses *every other finding* — it is not "this name,
  plus the real drift". Everything the refusal says is about one column and a
  rename, which reads like a cosmetic nit, and an operator running
  `on_critical: warn` reads a cosmetic nit and ships.

  Measured on confiture 1.26.0, one table, three databases
  (`.phases/2026-09-29-confiture-1-26-probe/probe_403_masks.py`): a dropped
  column was `CRITICAL missing_column` with bare names, and **byte-identically
  invisible** beside a `"createdAt"` — the same output as a tree with no drift
  at all. The refusal now ends "confiture refuses before it compares, so NO
  drift was measured: this schema is unchecked, not clean", and only that
  refusal carries it, so the sentence keeps meaning something.

- **`escalate` was validated by the config loader and by nothing else**
  ([#262](https://github.com/fraiseql/fraisier/issues/262)'s shape).
  `check_schema_drift(escalate=…)` accepted any string, and `_escalate` filters
  warnings by membership — so a misspelt kind matched nothing, promoted nothing,
  and left the gate passing. An operator who wrote `missing_indexes` had said
  "stop the deploy that loses an index", nothing said otherwise, and every such
  deploy shipped. `checks` was already guarded against exactly this ten lines
  above in the same function.

  The gate now refuses a kind outside `ESCALATABLE_KINDS` before it runs
  anything, the way it already refused an unknown check name.

- **⚠️ An apostrophe inside a quoted identifier blinded the names check.** It
  blanked string literals *before* it knew where identifiers were, so a name
  like `"Licence d'impression sécurisée intégrée"` opened a literal that ran to
  the next apostrophe anywhere in the file and erased everything between.

  Found by running the check over a real 700-file, 4MB production schema rather
  than over its own fixtures. There it swallowed 89 lines into a single
  multi-kilobyte "identifier" built out of two view definitions and the comment
  bodies between them — and, far worse, **any genuine offender inside the
  erased span went unreported**. A schema the gate will refuse would have been
  blessed by doctor and failed mid-deploy with the migrations applied, which is
  the exact failure this check exists to prevent.

  Identifiers, literals, comments and `$tag$` bodies are now matched in one
  left-to-right pass, so a `'` inside an identifier is consumed by the
  identifier and a `"` inside a literal by the literal.

- **The names check missed 23 keywords it should have refused.** Its keyword
  table came from `pg_get_keywords()` `catcode = 'R'` alone, excluding `'T'` on
  the premise that a type/function-name keyword is bare-legal as a column name.
  It is not — and the categories read backwards from what their names suggest:

  ```
  CREATE TABLE t (left text)      -- syntax error   (catcode T)
  CREATE TABLE t (between text)   -- accepted       (catcode C)
  ```

  `left`, `right`, `join`, `inner`, `outer`, `like`, `is`, `similar` and
  `verbose` among them, so a project carrying one passed `fraisier doctor` and
  then had its deploy refused — the exact failure the check exists to prevent.
  `_QUOTE_REQUIRING_KEYWORDS` is now 101 words from catcodes `R` and `T`,
  regenerated from PostgreSQL 18.4, the grammar confiture parses with. `'C'`
  stays excluded, now measured rather than assumed.

  This matches confiture's own predicate — `quote_identifier(name) != name` —
  and **deliberately** inherits its one over-report: a `T` word really is
  bare-legal as a function name, and confiture flags it anyway because its
  predicate does not look at the object's kind. The check exists to predict the
  refusal, not to be right about PostgreSQL, so it follows. A test says so.

### Removed

- **`post_migrate_check_constraint_coverage`**, the doctor check v0.82.0 added
  for [#412](https://github.com/fraiseql/fraisier/issues/412). Its premise was
  "confiture grades a lost constraint a warning", which is false on every
  confiture this range admits — it could only emit advice that is now wrong,
  and once the constraint kinds left `ESCALATABLE_KINDS` its fix hint told the
  operator to write a config that fails validation. The signal it existed to
  provide is now the gate failing.

## [0.82.0] - 2026-09-27

**A halted migration reported a successful deploy.** Plus the confiture work
fraisier had not picked up: the subprocess wrappers now read the contract
instead of the console, and a doctor check that warns about a bug confiture
fixed goes quiet at the release that fixed it.

A count ceiling bounds the pre-migrate dump corpus, the integration suite stops
competing with another run of itself, and the confiture lock moves to 1.25.1 —
whose own fix for a foreign key re-pointed at the wrong table came out of the
probe written to audit it for this release.

### Fixed

- **⚠️ `migrate_up()` reported `success=True` when confiture halted with
  migrations unapplied** ([#417](https://github.com/fraiseql/fraisier/issues/417)).
  `MigrateUpResult.has_errors` is `not success and len(errors) > 0` — it needs
  **both**. Confiture halts the chain at a `requires_superuser` migration and
  returns `success=False` passing *no* `errors` argument, so `has_errors` is
  `False` and the halt read as a clean run. fraisier branched on `has_errors`
  and never on `success`, at two sites: `migrate_up()` — the live path for
  every deploy strategy — and the `pre_migrate_verify` rehearsal, which logged
  "Dry-run-execute passed" for a rehearsal that stopped early, so the
  verification licensing the real run had verified less than it claimed.
  `result.pending` and `result.skipped_superuser` were discarded on both.

  Both now branch on `success` and name the migration that stopped the chain
  and how many are left unapplied.

  **This fails deploys that previously passed.** That is the point — the
  alternative is an app started against a half-migrated schema — but it is a
  new failure mode. fraisier never sets or scaffolds `requires_superuser`, so
  it fires only for a project whose own migration declares it.

  No test caught this because every fixture built results that either succeed
  or carry errors: `mock_result.has_errors = False` on a `MagicMock` never
  executes the property. The new tests build real `MigrateUpResult` objects,
  and `ty` immediately rejected the first one for putting `str` where
  `MigrationApplied` belongs — which is the argument for real objects in one
  line.

- **Every `confiture migrate rebuild` reported 0 migrations**
  ([#414](https://github.com/fraiseql/fraisier/issues/414)). It prints
  `Migrations marked: N`, which matched neither text pattern, so the count
  fell through to zero and nothing failed, so nothing noticed. `migrate` and
  `rebuild` now pass `--format json` and read `applied` / `rolled_back` /
  `marked` from the typed payload. A console layout is not a contract.

  Note those are the **serialized** names, not the result objects' attribute
  names — `to_dict` writes `migrations_applied` as `applied`. This fix first
  shipped the attribute spelling, which appears in no payload, so it would
  have counted every run as zero: the defect being fixed, reintroduced by its
  own fix, and invisible because the tests were hand-written dicts using the
  same wrong names. The fixtures are now captured from live runs
  (`REAL_UP_PAYLOAD`), with a premise test asserting the attribute name is
  absent from a real payload. Caught in review, not by the suite.

  Only `applied` has a published schema (`migrate-up`).
  `migrate-down-to.schema.json` covers a *different* command — `migrate
  down-to`, whose payload is `{from, to, rolled_back, skipped, errors}` —
  while fraisier runs plain `migrate down`, which has none; nor has `migrate
  rebuild`. So `rolled_back` and `marked` rest on `to_dict` alone upstream,
  which is why all three are pinned here by captured payloads.

- **The integration suite no longer competes with another run of itself**
  ([#418](https://github.com/fraiseql/fraisier/issues/418)). These tests build
  and drop real databases on whatever cluster they discover, which on a
  developer machine is the default local one. That is enough to stall anything
  latency-sensitive sharing the server: measured, an unrelated project's HTTP
  suite saw **no request for 10.3 seconds** while its own slowest query was
  5 ms, tripped a 10-second client timeout and lost a test. The cost lands on
  whoever has a timeout rather than whoever caused the load, so it is close to
  undiagnosable from the affected side — the evidence is in a third process's
  journal.

  On a discovered server the suite now takes a PostgreSQL advisory lock for the
  **whole run**, so a second run waits instead of competing. Per-build locking
  would have let two runs interleave between builds, which is the interleaving
  that produced the stall.

  Deliberately `pg_try_advisory_lock` in a bounded poll, not the blocking form:
  a run that died holding the lock must not hang every later one. Release is by
  **disconnect** — PostgreSQL drops session advisory locks when the connection
  goes, so no orderly unlock is needed in exactly the cases where nothing
  orderly runs. After ten minutes the suite says so and runs anyway. A
  container the harness starts itself is private, cannot be contended, and
  takes no lock.

  This serialises the suite with *itself* only; nothing here can lock a process
  that does not participate. `development.md` now says so, and shows how to
  point `FRAISIER_TEST_PG_URL` at a dedicated cluster.

### Added

- **`pre_migrate_dump.keep_last`: a count ceiling on the gate's dump corpus**
  ([#419](https://github.com/fraiseql/fraisier/issues/419)). `retention_hours`
  bounds the corpus by age, which on a busy day bounds nothing — the number of
  dumps kept is the number of migrating deploys in the window. Measured on
  production: 12 migrating deploys in 72 h at ~3.5 GB each, about 42 GB held by
  the gate, on the partition that also carries PGDATA.

  ```yaml
  pre_migrate_dump:
    retention_hours: 72   # prune dumps older than this…
    keep_last: 3          # …and anything beyond the newest 3 valid dumps
  ```

  Either rule alone is a complete policy; set together, a dump goes when it
  fails *either* one.

  **It is not the mirror of `keep_minimum`.** The floor exempts dumps from a
  removal rule that already exists; the ceiling has to create one, because
  every dump inside the retention window was kept without being a deletion
  candidate at all. `CleanupOutcome.removed_by_ceiling` is a second overlay on
  `removed` — like `invalid`, never a fourth partition member — so the log can
  distinguish dumps that were deleted despite not being old.

  **A ceiling below the floor is rejected, not resolved.** `keep_last <
  keep_minimum` asks for a corpus that cannot exist, and silently honouring
  either value is how a configuration ends up meaning something nobody chose.
  Config validation rejects it and `cleanup_old_backups` raises for callers
  that bypass validation. That also keeps the two rules from contending for
  one dump, which `floor_was_load_bearing` depends on.

  `keep_last >= 1` is enforced: the newest dump is the rollback point for the
  migration about to run, the same reason the gate passes `keep_minimum=1`.

- **`database.pre_migrate_dump` is validated at all.** The block was read with
  `.get()` and never checked. Only `keep_last` is validated for now — a wrong
  value there is worse than an absent one — and, as with `post_migrate_check`,
  it is validated whether or not the gate is enabled, because a typo found on
  the day someone switches the gate on is found too late.

### Changed

- **A confiture failure is classified by its exit code, not by its English.**
  `classify_error` matched substrings of confiture's prose and answered in a
  vocabulary that is not the contract's — `lock_error` where the contract says
  `lock_contention`, `connection_error` where it says `db_unreachable`. Worse,
  prose was matched *first* and the frozen exit code was only the fallback, so
  one tool answered to two names depending on which wrapper you called. Both
  subprocess wrappers now use `classify_confiture_failure(returncode,
  envelope_error_code(stdout))`, as the preflight path already did.
  `classify_error` stays for `docker_compose`, a different tool with no
  contract.

  **The prose is demoted, not discarded.** Exit 1 is the contract's
  deliberately unclassified bucket — "generic failure: SQL or hook execution" —
  and there a message reading `column does not exist` carries strictly more
  than the exit code does, so it still refines the class. What the old order
  got wrong was letting prose overrule a class confiture *had* committed to:
  that is how a retriable exit 6 became `lock_error`, a string that is not a
  member of `ConfitureFailureClass` at all, putting the one retriable failure
  outside the vocabulary that marks it retriable.

  ⚠️ `--format json` **moves the error between streams**: measured on 1.23.1, a
  failing `migrate up` writes 154 bytes to stderr and nothing to stdout in text
  mode, and a 417-byte envelope to stdout with nothing on stderr in JSON mode.
  Adding the flag while still reading `stderr` would have silently blanked the
  error in every deploy report. `envelope_error_message()` reads the envelope,
  with stderr kept as the fallback.

- **`post_migrate_check_alter_safe` goes quiet on confiture 1.11.0 and above**
  ([#415](https://github.com/fraiseql/fraisier/issues/415)). It warns about a
  DDL tree that reaches its final shape through `ALTER TABLE … DROP COLUMN`,
  because confiture's expected schema did not fold the drop and a correct
  database was reported `CRITICAL missing_column`. Confiture fixed that, and
  the check had gone on warning about a failure that can no longer happen.

  Bisected against a live database, applying #407's tree verbatim so anything
  reported is a false positive by construction:

  | confiture | verdict on a correct database |
  |---|---|
  | 1.10.1 | **gate fails** — 2 × CRITICAL `missing_column` |
  | 1.11.0 | passes, no items |
  | 1.12.0 – 1.14.0 | passes, no items |

  1.10.1 is the control: with no version that still reproduces, "clean
  everywhere" would equally describe a probe that measures nothing.

  Gated rather than deleted. The floor is `>=1.0.0`, a project resolving 1.10.1
  is inside the declared range, and there the warning is true — the defect was
  that the check was unconditional, not that it was wrong.

- **confiture: the lock moves 1.23.1 → 1.25.1, and the upstream half of #417 is
  fixed** (confiture#432). A `requires_superuser` halt now always carries its
  error, and `MigrateUpResult.has_errors` is redefined from `not success and
  len(errors) > 0` to plain `not success`. fraisier's own fix is unaffected —
  it branches on `success` — and it stays necessary, because the floor is
  `>=1.0.0` and every confiture below 1.24.0 still reports the halt as a clean
  run.

  The cap does not move; it is already `<2`. These are retrospective audits of
  versions users resolve today, not lifts.

  **1.24.0**, measured on both versions rather than read from the changelog:

  - `dataclasses.fields(MigrateUpResult)` is identical on 1.23.1 and 1.24.0 —
    no field added, renamed or dropped — so nothing fraisier constructs or
    reads moved. Only the `has_errors` body, a new read-only `halted` property
    and docstrings.
  - The JSON error envelope is unchanged: the same failing command gives one
    identical key set, `CONFIG_004`, exit 5, a 433-byte payload on stdout and
    an empty stderr on both. `envelope_error_message()` and
    `classify_confiture_failure()` are untouched. 1.24.0's credential
    redaction masks a password inside an error without moving a key or a
    stream — a straight improvement on a path fraisier persists into a deploy
    report.
  - From 1.24.0 a halt fills `errors`, so fraisier reports **confiture's**
    wording for it instead of the line it builds from `skipped_superuser`.
    Both paths are pinned, because the floor keeps both reachable.
  - The rest of it is `confiture lint` — `db/project.yaml`, the
    `tenant_002`–`tenant_005` family, `sec_003` — a command fraisier never
    invokes.

  **1.25.0** is breaking on the model's wire and inert here — but its changelog
  names *drift* among the consumers that used to misread a dotted name, and
  that is this gate's path, so the inertness was measured rather than reasoned.
  A foreign key's `ref_table` and an index's `table` become
  `RelationName(schema, name)` objects in `SchemaModel.to_json()` and in a
  change's `details`; fraisier reads none of them, and the gate parses only
  `drift_items` with `kind`/`severity`/`object`/`message` plus the counters.
  `.phases/2026-09-27-confiture-1-25-probe/driver9.py` drives fraisier's own
  `check_schema_drift` over a cross-schema foreign key and an index on both
  versions: same verdicts, byte-identical payloads. `naming_003`/`naming_004`
  and `DIFFER_403` ride on `confiture lint` and `migrate diff`, neither of
  which fraisier invokes.

- **A re-pointed foreign key can now be made to stop a deploy**
  (confiture#501, found by the probe above and fixed in confiture 1.25.1).
  Scenario Z re-points a foreign key at a same-named table in another schema.
  Every confiture up to 1.25.0 answered `has_drift: false` and passed that
  database clean — `_same_constraint` compared a *named* constraint by its name
  and never reached the definition, so a key referencing the wrong table was
  not drift at all. 1.25.1 pairs by name and then compares columns, referenced
  table and columns, referential actions and deferrability, reporting a
  difference as the new warning kind `constraint_mismatch`: on that scenario,
  558 bytes and no items becomes 914 bytes and one warning. A `CHECK` stays
  name-only, because PostgreSQL stores its text analysed.

  `constraint_mismatch` joins `ESCALATABLE_KINDS`. The gate still passes it by
  default, as it does every warning kind, but `post_migrate_check.escalate` can
  now be asked to make a re-pointed key fatal — the closed list refused that
  configuration before, so the request was a validation error. Note what this
  says about `escalate` generally: it promotes an item confiture reported and
  cannot invent one, so no setting on this side could have stopped that deploy
  before 1.25.1.

- **A premise test was pinned to one side of the floor.**
  `test_migrate_halt_is_not_success.py` asserted `has_errors is False` for a
  halt — the whole point of #417, and false on 1.24.0, where that same
  constructed shape answers `True`. It failed the day 1.24.0 published, on a
  tree whose behaviour was correct the entire time. It now reads the installed
  distribution, pins both answers, and pins the invariant that holds on every
  version in range: `success` is `False` for either halt shape. A premise that
  only holds on half the versions a floor admits is not a premise.

### Known, not fixed

- Pruning still runs only inside a deploy, so a busy stretch followed by a
  quiet week holds the whole corpus until someone deploys. `keep_last` bounds
  the worst case; the steady state needs a prune that is not a side effect of
  deploying, filed as
  [#420](https://github.com/fraiseql/fraisier/issues/420).

## [0.81.0] - 2026-09-23

**confiture 1.15.0 reports the lost foreign key that v0.80.0 recorded as
invisible — and grades it a warning, so the gate still passes. The item now
exists, which is the whole difference: `escalate` is how a deploy says it will
not accept losing one.**

### Added

- **`database.post_migrate_check.escalate`** — warning-graded drift kinds that
  must fail the gate rather than warn
  ([#412](https://github.com/fraiseql/fraisier/issues/412)).

  ```yaml
  post_migrate_check:
    enabled: true
    checks: [live-drift]
    on_critical: fail
    escalate: [missing_constraint]
  ```

  **Empty by default**, so a gate that ran yesterday returns the same verdict
  today. The vocabulary is closed — `missing_constraint`, `default_mismatch`,
  `type_mismatch`, `nullable_mismatch`, the four warning kinds a live confiture
  actually emitted in the audit below — and a name outside it is a config error
  rather than a gate that quietly declines to fire. An operator who writes
  `missing_constraints` has asked for a promise, and silence is exactly the
  failure this gate exists to prevent. `extra_constraint` is deliberately
  absent: confiture grades it `info`, a constraint the database has and the DDL
  does not name is not a loss, and accepting it would sell a promise the gate
  cannot keep.

  An escalated item is **re-graded** to critical rather than carried across at
  its original severity, so the log reads the way the verdict now behaves. The
  message is confiture's own words either way; only the grade is fraisier's.
  The exit code stays confiture's too — it graded that database shippable, and
  disagreeing with it must not be laundered into a claim about what it returned.

- **`fraisier doctor` reports the gap before a deploy meets it**:
  `post_migrate_check_constraint_coverage` warns when a `live-drift` gate runs
  `on_critical: fail` without escalating `missing_constraint`, and names the
  line that closes it. `on_critical: warn` is a skip — the item already reaches
  the log on every run, so nothing is silently unkept.

### Changed

- **`fraiseql-confiture` is locked at 1.18.0 (was 1.14.0).** The `>=1.0.0,<2`
  range is untouched — this is **not a cap lift**; the previous four releases
  were. The lock moves four minors, all published within four days.

  **This is the first hop under the `<2` cap that is on the gate's path.** Every
  earlier one landed in `core/differ.py`, which `core/drift.py` does not import.
  This one rewrites the check itself: across `v1.14.0..v1.18.0` `core/drift.py`
  moves 772 lines, `core/live_objects.py` is deleted outright,
  `core/schema_analyzer.py` loses two thirds of itself, and
  `core/type_lattice.py`, `cli/commands/validate_checks.py` and
  `core/desired_state.py` all change. So v0.80.0's "the two live-drift
  dependencies that did change are inert" does not carry forward, and nothing
  here was inferred from it.

  **1.15.0 emits `missing_constraint` and `default_mismatch` (both warning) and
  `extra_constraint` (info)** (confiture
  [#308](https://github.com/fraiseql/confiture/issues/308),
  [#309](https://github.com/fraiseql/confiture/issues/309)), comparing defaults
  as parse trees rather than text. Measured, 1.14.0 → 1.15.0 on one database:

  ```
  I_fk_dropped          1.14.0  exit=0  drift_items: []
                        1.15.0  exit=0  warning:missing_constraint
  J_check_dropped       1.14.0  exit=0  drift_items: []
                        1.15.0  exit=0  warning:missing_constraint
  K_unique_dropped      1.14.0  exit=0  drift_items: []
                        1.15.0  exit=0  warning:missing_constraint
  N_table_check_dropped 1.14.0  exit=0  drift_items: []
                        1.15.0  exit=0  warning:missing_constraint
  O_pk_dropped          1.14.0  exit=0  drift_items: []
                        1.15.0  exit=0  warning:missing_constraint
  R_default_changed     1.14.0  exit=0  drift_items: []
                        1.15.0  exit=0  warning:default_mismatch
  ```

  **1.16.0's envelope is additive**, which had to be measured rather than read:
  `dbops/drift.py:_reports` refuses any payload that is neither a `checks`
  envelope nor a bare report carrying `has_critical_drift`, and that refusal is
  `passed=False` — an envelope that nested or reordered one key would have
  failed *every* deploy, not just a drifted one. It does not. `migrate validate
  --format json` gains exactly `ok`, `command` and `parser`;
  `has_critical_drift` stays top level, the two-check form still carries
  `checks`, and `confiture build --format json` gains the same three with
  `success`, `warnings` and `duplicates` untouched.

  Measured over twenty live states on one PostgreSQL 18.4 per version, each
  reported twice — as confiture's own payload and as the `DriftResult` fraisier
  derives from it. **Every verdict change lands in 1.15.0; 1.16.0, 1.17.0 and
  1.18.0 are byte-identical, every line.**
  `tests/integration/test_post_migrate_check_integration.py` pins the new
  verdicts against a real confiture, and fails on 1.14.0 — which is the alarm
  intended if the lock is ever moved back.

  1.15.0 deletes `core/function_signature_parser.py` with no alias.
  `FunctionSignatureParser` is not in `CONFITURE_IMPORT_SURFACE` — fraisier
  never imported it — so the floor probe is unaffected; only the audit probe had
  to switch to `function_signature_drift.declared_routines`. Recorded because it
  is a removal inside the library freeze the `<2` cap rests on. No integer and
  no symbolic code is added across all four releases:
  `confiture --exit-codes-json` is byte-identical, so `EXIT_CODE_SEMANTIC_CLASS`
  and `classify_confiture_failure` are untouched.

### Known, not fixed

- **A lost constraint is still exit 0 from confiture, and still passes an
  unescalated gate.** The defect [#412](https://github.com/fraiseql/fraisier/issues/412)
  names is closed on the reporting side and open on the grading side: confiture
  sees it, fraisier can be told to stop for it, and a project that says nothing
  deploys exactly as before. That is deliberate — the grade is upstream's to
  set, and overriding it unasked would fail deploys that passed yesterday — but
  it means the promise `on_critical: fail` makes is still not the promise an
  operator is likely to read into it until they add one line.

- **A column's length or precision is a warning, never critical.**
  `VARCHAR(50)` → `VARCHAR(100)` and `NUMERIC(10,2)` → `NUMERIC(10,4)` each
  report one `type_mismatch` and exit 0 on 1.14.0 through 1.18.0 alike. 1.15.0
  closed the constraint half of v0.80.0's note and not this one.
  `type_mismatch` is escalatable for a project that wants it fatal, which is as
  far as this side can honestly go.

- **`post_migrate_check_alter_safe` warns about a tree that is sound**
  ([#415](https://github.com/fraiseql/fraisier/issues/415)). #407's repro — a
  DDL tree reaching its final shape through `ALTER TABLE … DROP COLUMN`, and
  through the bare `DROP <column>` — is exit 0 with no drift item on 1.14.0,
  1.15.0, 1.16.0, 1.17.0 and 1.18.0, against a database applied verbatim from
  that same tree. The earlier probe reproduced `CRITICAL missing_column` on
  confiture 1.6.0 and 1.10.1, so the fold landed somewhere in 1.11.0–1.14.0 and
  the check has been warning about a sound tree since before this bump. The
  floor still admits a confiture where the warning is right, so it is
  unconditional where it should be version-gated. Filed rather than fixed here:
  it is not this bump's, and it wants its own measurement of which release
  folded the drop.

## [0.80.0] - 2026-09-20

**The confiture cap opens to the whole 1.x line, locked at 1.14.0. 1.13.0 and
1.14.0 are differ work, and the differ is not on this gate's path — measured, not
assumed. What made each earlier lift a release of ours is now pinned upstream.**

### Changed

- **`fraiseql-confiture` is capped `<2` (was `<1.13`), locked at 1.14.0.** The
  `>=1.0.0` floor is untouched, and `tests/test_confiture_dependency_floor.py`
  still holds it. The lock moves two minors: 1.13.0 and 1.14.0, both published
  the same day.

  **Why the cap is now the major line.** Every lift from `<0.47` to `<1.13` was a
  fraisier release re-auditing a confiture this repository cannot see, because
  the only pin on what fraisier uses was the floor probe here — `import_module`
  + `hasattr`, which a narrowed signature passes. confiture now pins it on its own
  side, in CI (fraiseql/confiture#324): every symbol in `CONFITURE_IMPORT_SURFACE`
  plus `exceptions.ValidationError`, the call shapes fraisier relies on
  (`Migrator.from_config`, `MigratorSession.up/down/status`, `RestoreOptions`, …),
  every argv fraisier spells flag by flag, and the exit integers closed at
  `0..8` — each row naming the fraisier file and line it protects. Its release
  policy makes 1.x JSON envelopes additive-only. `<1.0` remains the width that
  let #262 through; `<2` is not, because what went unpinned then is pinned now.

  Both releases rewrite `core/differ.py`: 1.13.0 gives `SchemaDiffer` a schema in
  its identity, so `tenant.tb_meter` and `etl.tb_meter` stop being one table
  (confiture #313); 1.14.0 gives it a single constraint reader, so a
  column-level `REFERENCES`, `UNIQUE` or `CHECK` is read at all, and a column
  type keeps its length and precision (confiture #315, #316, #317). Upstream
  measured 4 of 17 foreign keys parsed before the fix, and 4 of 433 tables
  permanently invisible on a real project.

  **None of it reaches fraisier.** `SchemaDiffer` is imported only by
  `cli/commands/diff.py`, `cli/commands/migrate/diff.py` and
  `core/git_schema.py`; the gate's argv is `--check-live-drift` /
  `--check-signatures`, and `core/drift.py` does not import the differ. Across
  `v1.12.0..v1.14.0`, `core/drift.py`, `core/type_lattice.py`,
  `core/validation/live_drift.py`, `cli/commands/validate_checks.py`,
  `core/schema_analyzer.py`, `core/live_objects.py` and `core/desired_state.py`
  are unchanged.

  Measured over thirteen live states on a DDL tree built to carry both releases'
  shapes — two schemas holding the same table name, and a column-level
  `REFERENCES … ON DELETE CASCADE`, `UNIQUE`, `CHECK`, `VARCHAR(50)` and
  `NUMERIC(10,2)`: **every verdict is byte-identical on 1.12.0, 1.13.0 and
  1.14.0** — exit code, `has_critical_drift`, drift items and warning count
  alike. `confiture build` emits a byte-identical schema but for its timestamp
  line, and fraisier's #408 invariant still holds against confiture's own parser
  on both versions.

- **The pin comment's header said "cap below 1.7" while the cap was `<1.13`.**
  Corrected in place, for the same reason v0.79.0 corrected the claim below it:
  a stale statement about the pin, sitting in the file that holds the pin.

### Known, not fixed

- **⚠️ The live-drift gate does not grade constraints at all.** Dropping a
  foreign key, a `CHECK` or a `UNIQUE` from the live database is exit 0 with no
  drift item — on 1.12.0, 1.13.0 and 1.14.0 alike. A deploy passes
  `post_migrate_check` with a constraint the DDL declares and the database has
  lost. This is upstream behaviour rather than anything this bump changed, and
  it was found by the audit probe rather than reported.

  1.14.0 is what makes closing it possible, because the differ can now read
  those constraints, but nothing routes them into `--check-live-drift`.

- **A column's length or precision is a warning, never critical.**
  `VARCHAR(50)` → `VARCHAR(100)` and `NUMERIC(10,2)` → `NUMERIC(10,4)` each
  report one `type_mismatch` warning and exit 0. 1.14.0's "a column's length or
  precision changing is now a change" is the differ's answer for
  `--require-migration`, which fraisier does not run — not this gate's.

## [0.79.0] - 2026-09-19

**The confiture cap moves to the 1.12 line, and the drift gate starts failing
deploys it used to pass.**

### Changed

- **`fraiseql-confiture` is capped `<1.13`, locked at 1.12.0**
  ([#410](https://github.com/fraiseql/fraisier/issues/410)). The `>=1.0.0` floor
  is untouched — it is a capability floor, and
  `tests/test_confiture_dependency_floor.py` still holds it. A two-minor hop:
  1.11.0 and 1.12.0.

- **⚠️ A missing view, materialized view, trigger or routine is now CRITICAL.**
  This is 1.11.0's change and it is the reason this bump is not routine. Measured
  on one live database, same DDL, `--check-live-drift`, 1.10.1 → 1.11.0:

  | live state | 1.10.1 | 1.11.0 and 1.12.0 |
  |---|---|---|
  | dropped view | exit 0, `drift_items: []` | exit 1, CRITICAL `missing_view` |
  | dropped materialized view | exit 0, `[]` | exit 1, CRITICAL `missing_matview` |
  | dropped trigger | exit 0, `[]` | exit 1, CRITICAL `missing_trigger` |
  | routine the DDL declares, live lacks | exit 0, `[]` | exit 1, CRITICAL `missing_routine` |

  **`post_migrate_check` with `on_critical: fail` will now stop deploys that
  previously went through.** Correctly — a migration that did not create a view
  the DDL declares is exactly the #395 class — but it is a new failure mode on a
  gate that runs after every migration, and the verdict names the object rather
  than the migration that skipped it. A project that cannot fix the cause
  immediately can set `on_critical: warn`.

  This also closes, from the other direction, the gap v0.78.0 recorded as a known
  one: a routine the DDL declares and the database has not got was invisible to
  `--check-signatures`, because confiture files it under `missing_from_db` and
  treats it as informational. `--check-live-drift` now grades it CRITICAL, so the
  gate catches it without fraisier opting into anything.

- **The pin comment's claim that "a dropped view, a dropped trigger and a changed
  routine signature are reported by neither" is corrected in place.** It was
  measured and true of 1.6.0 and 1.10.1. Leaving it would have been a false
  statement about current behaviour sitting in the file that pins the version.

### Fixed

- **The derived `--schemas` list could be narrower than confiture's own.**
  1.11.0 makes `--check-signatures` default to the schemas the source declares —
  fraisier's #408 fix, arriving upstream three weeks later — and an explicit
  `--schemas` **overrides** that default. So the list `_routine_schemas` derives
  stopped being merely helpful and became a thing that can do harm.

  Measured against confiture's own parser: a comment between `FUNCTION` and the
  qualified name — `CREATE FUNCTION /* rebuilt nightly */ core.fn()`, and the
  `--` form — makes fraisier's regex derive `public` alone where the parser
  derives `core`. On 1.11.0 that silently replaces a correct default with a wrong
  one: #408 again, one layer down.

  The derivation now matches the raw text *and* a comment-stripped copy and
  unions the two, so stripping is monotone — it can add a schema, never remove
  one, which keeps the pathological case (a `/*` inside a routine body) safe.
  Verified across 196 comparisons against confiture's parser: no input where
  fraisier's set is narrower.

  **The flag is still sent.** The floor is `>=1.0.0` and every version below
  1.11.0 defaults to `public`, so dropping it would re-create #408 for anyone on
  1.0–1.10.x. Dropping it safely would mean raising the floor to `>=1.11`, which
  is a capability decision, not a cap bump.

### Unchanged

- **1.12.0 is invisible to fraisier.** All three of its flagged behaviour changes
  are on `migrate verify` and `verify-checksums`, and fraisier invokes neither.
  Verified rather than assumed: the same probe re-run on 1.12.0 produces
  measurements identical to 1.11.0 — the `--schemas` derivation, the stale
  overload, and all four missing-object verdicts.

- **The rest of the call surface.** `build`, `migrate up`/`down`/`rebuild`/
  `status`, and `migrate preflight` are untouched across both releases. The
  `>=1.0.0` floor test imports every confiture attribute fraisier depends on and
  still passes, so nothing moved under it.

- **`--missing-is-drift` (new in 1.11.0, opt-in): not adopted.** Measured that
  `--check-live-drift` already reports a missing routine as CRITICAL
  `missing_routine`, and `live-drift` is the default check — the flag would add a
  second, narrower path to a verdict the gate already reaches, and only for
  projects that also enable `signatures`.

- **`--check-data-assertions` (new in 1.12.0): not adopted.** Advisory only. Its
  documented blind spot is worth knowing before anyone reaches for it: a
  schema-only database is not an *empty* one — `pg_dump --schema-only` populates
  the catalogue — so a guard deriving rows from `pg_class` is correct at
  preflight time and still warns.

### Note for `fraisier-core`

confiture 1.12.0 moves `migrate verify`'s documented success test from
`failed_count == 0` to `ok`. No Python code reads that payload, but the Rust
`fraisier-adapter-confiture` crate does, and it reports `ok: true` for a
ledger-less run that verified nothing. Filed as
[fraisier-core#58](https://github.com/fraiseql/fraisier-core/issues/58).
`fraisier/preflight.py`'s own `failed_count` is an unrelated abstraction and is
untouched.

## [0.78.0] - 2026-09-18

**The signatures half of the drift gate could never fire, and the live-drift
half fails a correct database when the DDL drops a column.**

### Fixed

- **`post_migrate_check`'s `signatures` check only ever inspected `public`**
  ([#408](https://github.com/fraiseql/fraisier/issues/408)). confiture's
  `--schemas` defaults to `public` and the gate sent a bare
  `--check-signatures`, so on any project that keeps its routines in
  `core`/`app`/`tenant` — every FraiseQL project, and the layout our own
  integration tests model — the check inspected a schema the project does not
  use and reported every database clean. It has been unable to fire since it
  shipped in v0.73.0.

  Measured on one database, same DDL, same confiture 1.10.1: the old argv exits
  0 with `stale_overloads: []` and `schemas_checked: ["public"]`; add
  `--schemas core` and it exits 1, names `core.fn_seen(timestamp without time
  zone)` and hands back the `DROP FUNCTION` that removes it.

  The schemas are now **derived, not configured**: `_routine_schemas()` reads
  the schema the gate has just built and passes every schema that declares a
  routine in it, plus `public`. That is the same text confiture parses its
  source side from, so the two cannot disagree, and adding a schema to the tree
  needs no second edit. `public` is always included, so this can only ever
  widen what the gate looked at.

- **A firing signatures check named nothing**. `--check-signatures` reports its
  findings in `stale_overloads`, not in the `drift_items` the live-drift report
  uses, and the gate read only the latter — so the first time it ever failed a
  deploy it would have said `0 critical schema drift item(s) after migration —`
  and stopped there, while the payload it had just read held both the signature
  and its remediation. Each stale overload is now a `stale_overload` drift item
  carrying the live signature, the ones the source declares, and confiture's own
  `DROP FUNCTION`.

  This half was invisible until the first half was fixed, which is the shape of
  the whole defect: a check that cannot fire cannot show you that its reporting
  path is missing.

### Added

- **`fraisier doctor` reports a DDL tree that will fail its own drift gate**
  ([#407](https://github.com/fraiseql/fraisier/issues/407)). confiture builds
  the gate's expected schema from its linting inventory, and that inventory
  folds only `ADD COLUMN` and `ADD CONSTRAINT` into a table. A tree reaching its
  final shape through `ALTER TABLE … DROP COLUMN` is therefore graded against a
  schema that still has the column, and a database applied verbatim from that
  same tree — correctly without it — is reported `CRITICAL missing_column`.
  With `on_critical: fail` that is a failed deploy on a correct migration,
  naming a column rather than the cause.

  The cause is upstream (fraiseql/confiture#301, reproduced on confiture 1.6.0
  and 1.10.1) and is not fixed here. The new `post_migrate_check_alter_safe`
  check scans the DDL behind every enabled `live-drift` gate and warns before a
  deploy finds out; `docs/deployment-guide.md` documents the trap and the two
  ways around it. A tree the doctor cannot read from where it runs is a `skip`,
  never a `pass`.

### Known gaps

- `signatures` reports **stale overloads only**. A routine the DDL declares that
  the database does not have lands in confiture's `missing_from_db`, which is
  informational and does not set `has_drift` — so the check will not catch a
  migration that forgot to create a function. That is the case this gate would
  most like to fail on; promoting it from this side would fail every deploy
  whose DDL is one function ahead of its database. Tracked upstream as
  fraiseql/confiture#303, and pinned by a test so the shape cannot change
  quietly.

## [0.77.0] - 2026-09-17

**The confiture cap moves to the 1.10 line.**

### Changed

- **`fraiseql-confiture` is capped `<1.11`, locked at 1.10.1**
  ([#405](https://github.com/fraiseql/fraisier/issues/405)). The `>=1.0.0`
  floor is untouched: it is a capability floor, not a preference, and
  `tests/test_confiture_dependency_floor.py` still holds it.

  The hop is **four published releases, not six**. 1.7.0 and 1.8.0 each have a
  release commit and a CHANGELOG entry upstream, neither has a tag, and PyPI
  goes straight from 1.6.0 to 1.9.0 — so a project taking this release resolves
  1.10.1, and the `build_003` work those two entries describe arrives inside
  1.9.0. Both are `confiture lint` releases, and fraisier never invokes `lint`.

  Most of the audit is what did *not* change: `core/drift.py`,
  `core/error_codes.py`, `core/builder.py`, `core/restorer.py`,
  `core/locking.py`, `core/view_manager.py`, `core/connection.py` and
  `core/function_signature_drift.py` are byte-identical to 1.6.0. The
  exit-code contract table `dbops/confiture_contract.py` imports live, the
  restore path, the distributed lock, and the implementations behind both
  checks the drift gate runs are untouched.

  Three changes reach a fraisier call site and none of them moves it. Confiture
  1.10.0 makes `migrate status`, `validate`, `fix` and `preflight` **read a
  `--config` they previously accepted and never opened** — a file that would
  not parse, or was not there at all, produced the same green output and the
  same exit 0 as a valid one, and `preflight` rendered its whole pre-deployment
  table against a configuration that did not exist. fraisier runs three of the
  four: the preflight config is the temp file `dbops/preflight.py` writes
  itself and confiture already read on that path, the drift gate reads its `-c`
  before confiture sees it, and `confiture_status()` has no caller. The same
  release fixes `rebuild()` to build from the environment it was handed rather
  than re-reading `db/environments/<name>.yaml` behind the caller's back, which
  fraisier reaches only through `fraisier db build --rebuild`, and where it is
  a correction.

  Confiture's `SchemaDiffer` rewrite (its #288) is the largest change in the
  range and is inert here: it is reached by `migrate validate
  --require-migration` and `migrate diff`, and the gate's argv is
  `--check-live-drift` / `--check-signatures`.

### Unchanged

- **The drift gate's verdict, measured rather than argued.**
  `fraisier/dbops/drift.py` runs confiture as a subprocess, so it is the one
  path where a bump can fail a deploy without the suite seeing anything. Both
  versions drove `check_schema_drift` against one live PostgreSQL 18 database
  over a DDL tree carrying `text[]`, `int[]`, `integer[][]`, `json`, `jsonb`,
  `bit(3)`, `bit varying(8)`, `citext`, `timestamptz`, an `ALTER TABLE … ADD
  COLUMN`, an `ALTER COLUMN … TYPE`, an index, a view, a trigger and three
  routines — in six live states: matching, a dropped column, an array column
  collapsed to its element type, a column left at its pre-`ALTER` type, a
  dropped view and trigger, and a changed function signature. **Every
  `DriftResult` is byte-identical between 1.6.0 and 1.10.1**, verdict, exit
  code, critical items, warnings and build notes alike; the dropped column is
  `CRITICAL missing_column`, exit 1, on both.

- **No behaviour of fraisier's own changes**, and no test did: 5794 passed / 1
  skipped, the v0.76.0 baseline exactly.

### Upgrade note

**The confiture you resolve after this release is stricter, in ways unrelated
to fraisier's own paths.** If you invoke confiture directly — in your CI, a
Makefile or a pre-commit hook — four changes can turn a green run red:

- `migrate validate --require-migration` now reports sixteen further object
  kinds (views, routines, triggers, policies, extensions … and `ALTER TABLE …
  ADD COLUMN`, which had no column gate at all), so a tree that added any of
  them without a migration starts failing — correctly. A schema confiture
  cannot parse is now `is_valid: false` rather than a green skip.
- `migrate status|validate|fix|preflight --config <missing or unparseable>`
  exits 5 where it exited 0. A CI step that pointed at a path that does not
  exist has been reporting on nothing.
- `confiture sync` no longer truncates each target table with `CASCADE` as it
  copies, which was emptying tables it had already synced while reporting
  success. If you sync between related tables, your previous runs were probably
  short of rows.
- A misspelled anonymization strategy is `CONFIG_002` rather than a silent
  `[REDACTED]` column.

**Also worth knowing about the gate's warnings.** A database applied verbatim
from its own DDL reports nine `type_mismatch` warnings on the probe tree above
(`varchar(50)` vs `character varying`, `text[]` vs `array`, `citext` vs
`user-defined`, `pg_catalog.json` vs `json`), a real `int[]` → `int` change
appears as one more warning in that noise, and a dropped view, a dropped
trigger and a changed routine signature are reported by neither version. This
is confiture's live-drift comparison, identical on 1.6.0 and 1.10.1 and
unchanged by this release; warnings never reach
`passed = not has_critical_drift`, so no verdict moves. Do not read a short
warning list as agreement between the two sides.

## [0.76.0] - 2026-09-12

**The drift gate keeps the build's own diagnostics.**

### Fixed

- **A build that warns and exits 0 no longer loses the line explaining the
  drift the gate is about to report**
  ([#401](https://github.com/fraiseql/fraisier/issues/401)).
  `fraisier/dbops/drift.py` kept `confiture build`'s output only inside its
  `returncode != 0` branch, so the diagnostic reached the operator on exactly
  the path where it was least needed. `DriftResult` gained `build_notes`, and
  `summary()` reports them next to the verdict — a clean gate logs them and
  passes; they are never drift and never change `passed`.

  Measured under confiture 1.5.0: an `exclude` pattern that had stopped
  matching printed `CONFIG_013` and exited 0, the built schema grew by a file,
  and the gate failed the deploy naming an extra object with no mention of the
  sentence that explained it.

- **A failed build is now explained by its envelope, not by a progress line.**
  `--format json` splits confiture's streams the other way round from what a
  reader expects: `{"ok": false, "error": {…}}` goes to stdout and only the
  progress line to stderr. The gate's existing `(stderr or stdout)` would have
  handed the operator `🔨 Building schema for environment: production` in
  place of `SCHEMA_001` and its remediation hint, so the failure branch reads
  the envelope too. This is a regression that the obvious spelling of the fix
  above would have introduced; it never shipped.

### Changed

- **The drift gate's build passes `--warn-duplicates`.** Without it the channel
  above is provably silent: measured against confiture 1.6.0 over a tree with a
  duplicated table and a file pglast cannot parse, the gate's previous flags
  produce `warnings: []` and `duplicates: []`. `SCHEMA_206` needs this flag;
  `SEED_002`/`SEED_003` need `--sequential`, which `--schema-only` excludes.
  It reports and builds — never `--fail-on-duplicates`, which would turn a
  reportable fact into an unreachable verdict. Measured cost on a 1001-file DDL
  tree: 0.52s → 0.77s; at 200 files, unmeasurable.

  So an object defined in two of the build's files is now reported on every
  deploy that runs the gate. That is a new diagnostic on existing projects, and
  it cannot fail one.

### Unchanged

- **No dependency floor moves**, and this was measured at the floor rather than
  assumed. Under confiture **1.0.0** the gate's new argv verbatim exits 0,
  writes its schema, and returns an envelope whose `warnings` key is present and
  empty and whose `duplicates[]` is already populated. A file pglast cannot
  parse is still console prose there — that diagnostic only became a payload
  entry in 1.6.0 — so the channel degrades gracefully instead of breaking:
  `build_001` from the floor, `SCHEMA_206` from the lock. `>=1.0.0,<1.7` stays
  exactly where v0.75.0 left it.
- The verdict itself: `passed = not has_critical_drift`, as before.

## [0.75.0] - 2026-09-10

**Confiture's 1.6 line — and a hop over the aid that would have explained it.**

### Changed

- **`fraiseql-confiture>=1.0.0,<1.7`** (was `<1.4`), lock at 1.6.0
  ([#400](https://github.com/fraiseql/fraisier/issues/400)). Three releases on
  three consecutive days. The `>=1.0.0` floor is untouched: it is a capability
  floor for `--check-live-drift` on schema-qualified DDL (#395), not
  housekeeping.

  All three land on exactly one file fraisier reads, `core/builder.py`.
  `core/migrator`, `core/restorer`, `core/locking`, `core/view_manager` and
  every `migrate` subcommand are byte-identical to 1.3.0.

  **1.4.0 is a `confiture lint` release**, a command fraisier never invokes.
  Its one reachable change makes `build.sort_mode: hex` ordering *total*: 1.3.0
  used the filename's own prefix as the whole sort key, so
  `020_app/00001_create.sql` tied with `010_core/00001_create.sql` and `rglob`
  broke the tie — emitting the app directory before the core schema it depends
  on — and a lowercase `009a` was not read as a prefix at all, so it sorted
  after `0100`. A correction, not a regression. The order is the digest, so
  `compute_hash()` moves once for a hex-mode project; both consumers self-heal
  (`TemplateManager.ensure_template` rebuilds on a hash it does not recognise,
  and the drift gate builds its expected schema fresh every run).

  **1.5.0 changes which files a build reads.** `include`/`exclude` globs move to
  gitignore's dialect, the `order` key on an `include_dirs` entry finally
  partitions the build, `recursive` alone bounds the walk, and a file selected
  twice is built once. A build can **grow**.

  **1.6.0 connects the build warning channel** (confiture #268, filed from this
  audit). `BuildResult` published a `warnings` array no code path ever wrote to,
  so a consumer reading `build --format json` — the right thing to do — could
  not see a diagnostic the console printed. It is a typed `BuildWarning` now:
  `code` / `severity` / `message` / `file`, resolved from the error-code
  registry.

  Both of 1.6.0's breaking changes miss fraisier: `warnings[]` entries became
  objects rather than strings, and `patterns[]` left
  `build --list-files --format json`. `dbops/drift.py` passes no `--format json`
  and reads only the exit code and the file written, and nothing here invokes
  `--list-files`. On exit codes, `error_codes` drops `CONFIG_013`/`CONFIG_014`
  and gains `SCHEMA_206`, `SEED_002` and `SEED_003`, all exit-0 carve-outs;
  `EXIT_CODE_SEMANTIC_CLASS` — the table `dbops/confiture_contract.py` imports
  live, with a vendored fallback — is untouched, so
  `classify_confiture_failure` cannot move.

  Measured rather than assumed, on the same tree through all four versions:
  `sort_mode: alphabetical` — the default, and the only mode fraisier's own tree
  and templates use — gives one selection and one digest on 1.3.0, 1.4.0, 1.5.0
  and 1.6.0 alike.

### Upgrade note — if you hand-write confiture `include`/`exclude` globs

**This cap is a single hop *over* confiture's migration aid.** v0.74.0 locks
1.3.0, so taking this release resolves straight to 1.6.0 and **never runs a
1.5.x** — the only line that emitted the transitional `CONFIG_013`/`CONFIG_014`
glob-migration diagnostics, which retire in 1.6.0 along with the replay that
computed them (confiture #263).

The consequence is a silently changed file selection. Measured on one project:

```
1.3.0  →  keep.sql
1.6.0  →  a/temp/t2.sql, keep.sql     ← the grown 1.5.0 selection, with
                                         no diagnostic on either stream
```

`exclude: ["temp/*.sql"]` dropped `a/temp/t2.sql` at any depth under the old
dialect and keeps it under the new one, because the pattern now names one place.

**Nothing fraisier scaffolds can trigger this.** The 1.5.0 knobs exist only on
an `include_dirs` entry written as a mapping, and fraisier writes none:
`scaffold/templates/core/confiture.yaml.j2` emits `database`, `schema`,
`compile` and `migrations` and no `include_dirs` at all. If your project's
`confiture.yaml` is hand-written with `include`/`exclude` globs, diff

```
confiture build --list-files
```

across the upgrade. It still works in 1.6.0 (just without `patterns[]`), and it
is the surface confiture recommends over the retired codes anyway — four of the
seven changed shapes never had a diagnostic at all.

## [0.74.0] - 2026-09-08

**Confiture's 1.3 line, and the migration it refuses to apply.**

### Added

- **`allow_destructive`, per environment**
  ([#398](https://github.com/fraiseql/fraisier/issues/398)). Confiture 1.2.0
  added a destructive gate: a migration that loses data — a dropped table or
  column, a narrowed type — is generated carrying a `destructive` marker and
  `migrate up` **refuses** it (`VALID_002`, exit 5) unless run with
  `allow_destructive`. fraisier never passed it, so such a migration could not
  be deployed at all.

  ```yaml
  environments:
    production:
      allow_destructive: false   # default; true is an explicit decision
  ```

  Threaded exactly like `allow_irreversible`: environment config →
  `APIDeployer` → `strategy.execute` → `migrate_up` → `MigratorSession.up`,
  which already accepted the flag. Both the `migrate` and `restore_migrate`
  strategies honour it. The default is `false` because saying yes to data loss
  is an operator decision, not something a deploy should infer.

### Fixed

- **A refused migration is a fraisier error, in fraisier's words** (#398).
  `migrate_up` caught only `LockAcquisitionError`, so the refusal arrived as a
  raw `confiture.exceptions.ValidationError` — **not** a fraisier
  `MigrationError`, which meant `_run_strategy`'s handler (the one that records
  how many migrations applied before re-raising, #272) did not catch it, and the
  operator was told to run `migrate up --allow-destructive`: a CLI fraisier
  never invokes.

  It is now a `MigrationError` naming the config key, with `steps_applied=0` —
  exact rather than defensive, because the gate runs before the first migration,
  so a refused deploy leaves the database untouched.

  The conversion keys on the **error code** `VALID_002`, not on the exception
  class. The destructive gate is the only `raise ValidationError` in confiture's
  whole `_migrator` package, so the class alone looks equivalent today — but
  "set `allow_destructive: true`" is the right remediation for that code and the
  wrong one for any other validation failure, and a wrong remediation sends the
  operator after a knob that will not help.

### Changed

- **`fraiseql-confiture>=1.0.0,<1.4`** (was `<1.1`), lock at 1.3.0
  ([#397](https://github.com/fraiseql/fraisier/issues/397)). Seven releases. The
  `>=1.0.0` floor is untouched: it is a capability floor for `--check-live-drift`
  on schema-qualified DDL (#395), not housekeeping.

  Three things reach fraisier across the range. **1.0.1's drift work is benign**
  — constraint-backed indexes (`t_pkey`, `t_code_key`) are no longer reported and
  every DDL-declared table's indexes are compared; `EXTRA_INDEX` is INFO and
  `MISSING_INDEX` is WARNING, neither ever CRITICAL, so `post_migrate_check`'s
  `passed = not has_critical_drift` cannot move. Strictly less noise.
  **1.2.0's destructive gate** is the entry above. **`VALID_002` and
  `DIFFER_401`** are new codes at exit 5; the contract table is keyed on the
  exit integer, so `classify_confiture_failure(5)` stays `INVALID_CONFIG` and
  the cross-repo contract test holds against the live table.

  1.1.0's desired-state `migrate diff --from/--to` and 1.3.0's expand/contract
  `migrate up --online` / `migrate steps` are inert: fraisier invokes neither.

## [0.73.0] - 2026-09-07

**The check nothing ran: does the migration leave the database in the shape the
code assumes?**

### Added

- **`database.post_migrate_check` — gate the deploy on confiture's live schema
  drift check** ([#395](https://github.com/fraiseql/fraisier/issues/395)). The
  deploy takes a pre-migration dump and can run post-migration SQL hooks
  (#204), and nothing between the two asked whether the target database is in
  the shape the migrations assume. Confiture ships that check; no fraisier code
  path invoked it.

  The failure it closes: `CREATE OR REPLACE FUNCTION` stores a **PL/pgSQL** body
  without resolving what it references, so a migration replaying a DDL file
  whose function body names a column the live table does not have **applies
  successfully**. The deploy reports success and the error surfaces at that
  function's next call, minutes or weeks later, in whichever code path calls
  first. The restore-based preflight does not catch it and is not wrong to miss
  it: it predicts whether the migrations *apply*, and they do. The fault is in
  what was applied.

  ```yaml
  database:
    confiture_config: db/environments/production.yaml
    post_migrate_check:
      enabled: true
      checks: [live-drift]      # live-drift | signatures
      on_critical: fail         # fail | warn
  ```

  **It runs after `migrate up`, not before** — which is not what the issue
  proposed, and the difference is measured rather than argued.
  `--check-live-drift` grades expected (the DDL) against actual (live) and rates
  `MISSING_TABLE` / `MISSING_COLUMN` CRITICAL. A pending migration that adds a
  table or column is, by definition, "in the DDL and not yet in live", so a
  `pre_migrate_check` fails closed on **every** deploy carrying one. With a
  single entirely legitimate pending migration: critical drift before `migrate
  up`, clean after. Only the post-migration position tells a deploy in progress
  apart from a broken schema. It sits beside the `post_migrate` SQL hooks and
  before the restart, where nothing is serving the new code yet — so failing
  closed needs no rollback, and the dump gate has already produced the rollback
  point.

  Three parts of confiture's contract are sharp enough that the module names
  each one and a test pins it. `confiture build` takes `--project-dir`/`--env`
  while `migrate validate` takes neither, so the build is addressed by project
  directory and the validate by an **absolute** `-c`; the env name is derived
  from the config's stem and then *proved* to round-trip to the same file, so
  the gate cannot silently compare live against another environment's DDL.
  Exit 1 is **overloaded** — critical drift *and* "schema file not found" — so
  the built file's existence is checked where the cause is still legible.
  And the `--format json` payload **changes shape with the number of checks**:
  one emits the bare report, two wrap them in a `checks` envelope where
  `has_critical_drift` is absent from the top level, so a reader that knows only
  the bare shape calls a drifting database clean while confiture exits 1.

  `migrate validate` has no `--database-url` and connects to whatever its `-c`
  names. When fraises.yaml overrides `database.database_url`, the gate compares
  connection targets and **refuses** on a mismatch: a check that inspects the
  wrong database and reports it clean is worse than no check. The gate also
  reads the config snapshot `_run_strategy` resolved rather than resolving a
  second time (#376).

  Every non-verdict outcome — a failed or truncated schema build, an
  unreachable database, an unparseable report, an unknown check name — is
  reported as *not passed* and distinguishable from a clean schema. `fail`
  means "stop me", and a check that did not run has cleared nothing; `warn`
  means "tell me, don't stop me", and that intent holds however it failed.

  New `doctor` check `post_migrate_check_buildable`: `confiture build` can only
  be pointed at an environment *name*, so a `confiture_config` outside
  `db/environments/` leaves the gate nothing to build. Without it that refusal
  lands mid-deploy, after the migrations have been applied.

### Changed

- **`fraiseql-confiture>=1.0.0,<1.1`** (was `>=0.38.0,<0.47`). A **capability**
  floor, not housekeeping: before 1.0.0 `--check-live-drift` was blind on
  schema-qualified DDL. `core/drift.py` took the table name with `(\w+)`, which
  does not match a dot, so `core.tb_meter` parsed as a table called `core`, and
  `core/schema_analyzer.py` read the live side with a hardcoded
  `table_schema = 'public'`. Measured side by side on the same database and the
  same schema file, live applied verbatim from its own DDL:

  | confiture | result |
  |---|---|
  | 0.46.0 | exit 1 — `CRITICAL MISSING_TABLE core` |
  | 1.0.0 | exit 0 — no schema drift detected |

  Admitting an older confiture would fail closed on every deploy of a
  multi-schema project while looking like a working gate — the #262 shape — so
  the floor is pinned by a test rather than by a comment. 1.0.0 also *freezes*
  the surfaces fraisier consumes: exit codes and their semantic classes, the
  JSON error envelope, the documented CLI, and the library API.

### Fixed

- **`confiture.core.error_codes` moved to `confiture.error_codes` in confiture
  1.0.0**, a move its changelog does not list among the breaking changes.
  `dbops/confiture_contract` resolves that table at fraisier *import* time, so
  the single hardcoded path became an `ImportError` that took every module
  reaching `dbops.confiture` down with it. It now tries both homes, newest
  first, and still degrades to the vendored copy rather than raising — a crash
  there is a crash in every fraisier command. The two cross-repo contract tests
  no longer skip on "confiture too old to export the table": under a `>=1.0.0`
  floor that is not a state this suite can be in, and a skip is not a pass.

## [0.72.0] - 2026-09-06

**Two ways a host ends up running code nobody installed there, and the deploy a
self-upgrade dropped.**

### Added

- **A dispatch a self-upgrade refused is re-fired after the upgrade**
  ([#367](https://github.com/fraiseql/fraisier/issues/367)). v0.66.0 made the
  loss *visible* — one ledger entry per dropped `(fraise, environment)`, and a
  `doctor` warning while any stands. It deliberately did not re-run them,
  because four decisions had to be made first and each can make things worse
  than the manual re-fire it replaces. They are made now:

  **Which ref: the branch head, never the recorded sha.** Without the refusal
  the push would have deployed, and any later push would have deployed after it
  — the end state is *branch head deployed*. Re-deploying the recorded sha
  would put back code newer pushes had superseded. There is no mode that does
  it.

  **What order: production last**, otherwise alphabetical by
  `(environment, fraise)`. Deterministic, and a replay mechanism that is itself
  broken breaks on a lower-stakes target first.

  **When: only on the restart the upgrade caused.** The worker writes
  `<lock_dir>/.replay-on-start` immediately before requesting the restart; the
  next start consumes it — reads and removes in one step — and replays only
  then. A webhook restarted for any other reason replays nothing.

  **What clears an entry: nothing here.** The replay dispatches through the
  same path a push takes, whose success branch already discharges the entry. A
  failed or unfinished replay leaves it standing and `doctor` still reports it
  — a replay that cleared on *attempt* would erase the record of what it was
  meant to recover.

  A target renamed or removed from `fraises.yaml` is not replayed. Switch the
  whole thing off with `webhook.replay_refused: off`; `off` still consumes the
  marker, so re-enabling later cannot fire a stale handoff.

### Fixed

- **`timeout:` reached the wrong thread, and could not end a blocked migration**
  ([#388](https://github.com/fraiseql/fraisier/issues/388)). Two things #384
  left standing.

  `deployment_timeout` injected its exception into
  `threading.main_thread()`. A deploy dispatched through the webhook's
  `BackgroundTasks` does not run there — so the timeout landed in uvicorn's
  event loop while the deploy carried on unbounded. The timer now targets the
  thread that entered the context manager, captured on entry.

  A migration waiting on the database was the one hang the timer could not
  reach: the wait is inside libpq, and `PyThreadState_SetAsyncExc` raises at the
  next bytecode boundary. The server can end it instead, and libpq accepts the
  GUC through the connection string — so the URL fraisier hands confiture now
  carries `statement_timeout` set to whatever is left of the deploy's budget.
  A stuck migration is cancelled, its transaction rolls back, and the deploy
  fails and releases the per-fraise lock instead of holding it indefinitely.
  `database.statement_timeout` overrides: `false` leaves the connection alone, a
  number pins that many seconds. Only applies when fraisier supplies the URL,
  and never outside a deploy, so a CLI migration is unaffected.

  Subprocess steps needed nothing: `LocalRunner.run` has always defaulted to
  `DEFAULT_EXEC_TIMEOUT`, which is why the issue's option B — killing the
  deploy's child process group — is not here.

- **A self-upgrade left every root helper running the old code**
  ([#391](https://github.com/fraiseql/fraisier/issues/391)).
  `maybe_self_upgrade` installs a newer fraisier into the deploy user's venv
  and restarts exactly one unit: the webhook. All four root helpers — systemctl,
  install, scaffold-install, unit-installer — run from that same venv as
  `Type=simple` daemons behind `Accept=no` sockets, so one process serves every
  connection and the upgrade on disk never reached them. They kept serving the
  old code until someone ran `scaffold-install`.

  Not new — every helper-side change since the helpers existed has had this
  property. v0.71.0's #382 was the first with a visible consequence: a
  self-upgraded host had a webhook that sends `enable` and a helper that refuses
  it, so every scheduled deploy failed at the timer.

  Each helper now compares the fraisier version it started with against the one
  installed on disk and **exits cleanly when they differ**; its socket unit is
  still listening, so the next connection starts it on the new code. The check
  runs when `accept()` times out — so an idle helper turns over within 30s of
  any upgrade rather than waiting for a caller — and again after each request,
  so a busy one turns over too. Never between accepting a connection and
  answering it.

  This adds no privilege and no allowlist entry: a helper only ends itself. It
  also works for any upgrade mechanism, not just the self-upgrade. A version
  that cannot be read leaves the helper running — staleness detection is not a
  new way for a root daemon to die.

- **`db reset` dropped the database without the deploy lock**
  ([#389](https://github.com/fraiseql/fraisier/issues/389)). #310 gave
  `db restore` the per-fraise lock the webhook takes around every deploy, after
  a restore timer fired mid-deploy and killed an in-flight `pg_restore`.
  `db reset` was left out — and it is the more destructive of the two:
  `reset_from_template` force-disconnects every client, **drops** the database
  and recreates it from its template. Run against a fraise mid-deploy it took
  the schema out from under a running migration.

  It now holds the lock across the reset and refuses loudly when a deploy holds
  it. No `--skip-if-locked`: `db restore` has one because its generated timer
  unit passes it and a skipped nightly restore is a non-event, but nothing
  schedules `db reset`, and a silently skipped reset would leave the operator
  with the database they were trying to replace.

  `db exec`, `db migrate` and `db build` still run unlocked.

### Changed

- **One ruff version across the repo**
  ([#361](https://github.com/fraiseql/fraisier/pull/361)). The `ruff-pre-commit`
  rev in `.pre-commit-config.yaml` is the single pin — `quality-gate.yml` and
  `publish.yml` both read it and `uv pip install ruff==${RUFF_VERSION}` — but
  `uv.lock` is resolved separately, so the autoupdate moved the hook and CI to
  a new ruff while a developer's `uv run ruff` stayed on 0.16.1. Both are now
  on 0.16.6, which is what the resolver picks: pinning the lock to the bot's
  0.16.5 would have reintroduced the skew from the other side.

## [0.71.0] - 2026-09-06

**The deploy path stops asking for privileges it cannot get.**

The second half of the v0.68.0 review: the three findings that needed a design
call or a host-side re-render, plus the hygiene the bundle owed. Each of the
three is the same shape — the deploy assumed something about its own
environment that had never been true, and nothing in the tests could see the
difference, because every one of them stubbed the boundary where the assumption
lived.

### Fixed

- **The scheduled deployer asked for a privilege it could not get**
  ([#382](https://github.com/fraiseql/fraisier/issues/382)).
  `ScheduledDeployer` ran `sudo systemctl daemon-reload`, `enable`, `start` and
  `restart` through its runner. Both units that host a deploy —
  `deploy-service.j2` and `fraisier-webhook.service.j2` — set
  `NoNewPrivileges=yes`, under which `sudo` exits 1 before doing anything, as
  the unit templates' own comments say for the install fallback. A scheduled
  fraise with a `systemd_timer` therefore failed at "Enabling timer" on every
  automated deploy — after the git pull and the dependency install — and only
  ever worked when someone ran it by hand.

  All four actions now go through `ServiceManager`, which prefers the root
  systemctl-helper socket the units are already provisioned with.
  `is_deployment_needed`, `health_check` and `_get_timer_state` keep their
  direct, unprivileged `systemctl is-active` / `show`: those need no privilege,
  so routing them through the manager would only have added a `sudo` fallback
  on a host with no helper.

  A helper that rejects the request now fails the deploy with the rejection and
  the remedy, instead of `Command 'enable' returned non-zero exit status 1`.

- **An invalid fraises.yaml was installed before anything validated it, and
  outlived the rollback**
  ([#383](https://github.com/fraiseql/fraisier/issues/383)). The deploy copied
  the checkout's `fraises.yaml` over the server copy first and validated it
  afterwards, indirectly, when `fraisier scaffold` ran against the file already
  at `/opt/fraisier/fraises.yaml`. The refusal aborted the deploy and rolled
  back **git only** — `_rollback_config`, written for exactly this, had no
  production caller and three tests that asserted only that it existed.

  Nothing looked wrong at first: the running webhook keeps its cached config.
  The *next* webhook start — a self-upgrade, a reboot, a `scaffold-install` —
  died in `lifespan` on `get_config()`, and so did `trigger-deploy`. The
  operator had been told to "fix the underlying error and redeploy", and no
  deploy route worked until someone repaired the `/opt` file by hand.

  The source file is now loaded and its environment validated *before* any
  copy, so an unusable config never reaches `/opt` and the previous deploy's
  routes keep working. The validation loads its own `FraisierConfig` rather
  than going through `get_config`, so an aborted deploy does not leave a
  long-running webhook pointing at the checkout.

  A deploy that does replace the file keeps the previous one beside it as
  `fraises.yaml.prev`, and puts it back wherever the git tree is reverted —
  `_restore_previous_state` and `rollback()`. The kept copy is dropped at every
  terminal point, so it never accumulates. Only the first replacement in a run
  is kept: `execute()` syncs twice, and the second would otherwise record the
  config this same deploy installed minutes earlier.

- **`timeout:` could not end a step, and reported the wrong thing when it fired**
  ([#384](https://github.com/fraiseql/fraisier/issues/384)).
  `deployment_timeout` delivers its exception with
  `PyThreadState_SetAsyncExc`, which raises at the next bytecode boundary —
  a thread inside a C-level wait reaches none until the wait returns. Neither
  root-helper socket client set a timeout at all, so a helper that accepted a
  connection and never answered held the deploy, its per-fraise lock and its
  `deploying` record open indefinitely, and `timeout:` could not end it.

  Both clients are now bounded by `derived_timeout()` — what is left of this
  deploy's budget, or `DEFAULT_EXEC_TIMEOUT` outside a deploy, floored at one
  second because `settimeout(0)` means *non-blocking*, not "expire now". A
  helper that does not answer fails the deploy naming the socket, the bound and
  the helper's own journal; it is not retried through the subprocess fallback,
  because the helper accepted the connection and may still be installing.

  `rollback()` no longer swallows `DeploymentTimeoutExpired` into its
  `except Exception`. A health-check rollback running when the budget expired
  was reported as `Rollback failed: DeploymentTimeoutExpired:` — the deploy
  timed out, and the record blamed the rollback. The timeout now reaches
  `_handle_timeout`, and its message says the previous version may be only
  partly restored.

### Changed

- **`timeout:` is documented as what it is** (#384): checked *between* steps,
  with each step carrying its own hard bound, and a step that blocks past the
  budget reported when it returns rather than interrupted. See "What `timeout:`
  guarantees" in `docs/deployment-guide.md`; a test pins the wording to the
  behaviour. Ending a blocked step outright — killing the child process group,
  or a `statement_timeout` through confiture — is
  [#388](https://github.com/fraiseql/fraisier/issues/388).

- **The webhook starts with an unloadable fraises.yaml**
  ([#383](https://github.com/fraiseql/fraisier/issues/383)) instead of failing
  its lifespan. It names the file and the loader's message in the journal at
  startup, `/health` answers, and every request that needs the configuration —
  a delivery included — answers a structured `configuration_error` rather than
  a bare 500. A webhook under `Restart=on-failure` that cannot start cannot be
  repaired by the redeploy the operator was told to run; one that starts and
  refuses can.

- **`enable` is a systemctl-helper action** (#382). It is gated by the same
  service allowlist as `stop`/`start`/`restart`; nothing new becomes reachable
  except `enable` on units the allowlist already names —
  `_collect_allowed_services` has included every scheduled job's
  `systemd_service` and `systemd_timer` since #239.

  **Hosts must be upgraded to act on it.** The action list lives in the
  fraisier version running the helper, and the service list in the last
  rendered scaffold. After upgrading fraisier on a host, run
  `fraisier scaffold && sudo fraisier scaffold-install --yes` to refresh the
  allowlist and restart the helper. Until then a scheduled deploy fails at the
  timer with a message naming exactly that.

- **`deployment.lock_dir` must be an absolute path.** `file_deployment_lock`
  and `is_deployment_locked` now refuse a relative one instead of `mkdir`-ing
  it against the process's working directory, where no other process would
  look for it. A relative value was never meaningful — the deploy user's cwd on
  a server is its home directory — and it is how a `MagicMock.__fspath__`
  string once became a committed directory tree in this repository.

- **`ServiceManager.enable(name)` is part of the interface.** `SystemdServiceManager`
  implements it via `systemctl enable`; `RcServiceManager` via
  `sysrc <name>_enable=YES`, stripping any systemd unit suffix, since rc.d has
  none.

## [0.70.0] - 2026-09-06

**The record said one thing, the deploy did another.**

Four issues from a read-only review of v0.68.0. Ten of its thirteen findings
were one defect at different heights: the record and the outcome were written
by different code, and nothing asserted they agree. `tests/test_status_file_truth.py`
is now that assertion — every terminal path of a deploy, one row each.

### Fixed

- **The status file records the outcome the deploy returned**
  ([#378](https://github.com/fraiseql/fraisier/issues/378)). Five paths wrote
  something else.

  On the socket-activated path — every `trigger-deploy` and every
  deploy-checker timer run — the daemon wrote `state="success"` after
  `deployer.execute()` returned, whatever the result was, `rollback_failed`
  included. It also blanked the commit sha it had just been given:
  `getattr(result, "commit_sha", None)` looks for an attribute
  `DeploymentResult` does not have. A `--wait` client got the true result over
  the socket; every later reader got `success`. The daemon now writes no status
  at all for a result `execute()` returned — the deployer owns its record, with
  its owner fields and its own `status_dir`.

  The daemon also wrote `deploying` *before* taking the lock, so a request
  refused by a running deploy landed as `failed: Deploy already running` on top
  of the record of the deploy that held it. A refusal now writes nothing.

  Health-check, smoke-test and timeout rollbacks returned `ROLLBACK_FAILED`
  when `migrate down` failed and filed `failed` — the state for which
  `fraisier status` renders the loud "ROLLBACK FAILED — schema dirty" banner is
  the one none of them wrote. The timeout path also overwrote the incident text
  ("Rolled back 1 of 2 migrations; 1 still applied. Do NOT restart the service
  until resolved.") with the timeout message, replacing the sentence that
  mattered with the one that did not.

  A pre-flight validation failure — a missing systemctl wrapper, a sandbox that
  cannot write where the deploy is about to — raised from *outside* `execute()`'s
  try block, past the failure handler. On the webhook path that left the record
  at `deploying` stamped with the webhook's own live pid, so
  `reconcile_orphaned_deploys` abstained for as long as that process lived, the
  deployments row stayed open, and nothing was notified.

- **The webhook deploys every fraise type the daemon does**
  ([#379](https://github.com/fraiseql/fraisier/issues/379)). The fraise-type
  table existed three times and the copies disagreed: the webhook's knew only
  `api`, `etl` and `docker_compose`. A push to a branch mapped to a `scheduled`
  or `backup` fraise was answered `202 deployment_triggered`, and the
  background task then logged "Unknown fraise type" and returned — no status
  write, no deployments row, no notification, no retry. The push looked
  accepted and nothing happened. There is now one table
  (`deployers/registry.py`), a tripwire test asserting no entry point keeps its
  own, and an unknown type records `failed` instead of vanishing.

- **`restore.target_owner` reassigns ownership**
  ([#380](https://github.com/fraiseql/fraisier/issues/380)).
  `REASSIGN OWNED BY CURRENT_USER TO :"owner"` was handed to `psql -c`, which
  passes its string to the server unlexed — psql never sees the variable and
  never substitutes it. Measured with psql 15, 16 and 18: all three answer
  `syntax error at or near ":"`. So every configured `target_owner` has failed,
  on every version, *after* the service was stopped, the database dropped and
  the backup restored — and the error blamed `pg_restore`, a step that had
  succeeded. Migrations did not run, the receipt was not written, and
  `db restore` restarted the service against a database whose objects belonged
  to the restoring role. The statement is now piped through `psql -f -`, the
  only form psql lexes, and an integration test executes it against a real
  server.

- **A failing scaffold or install reaches the journal with its own stderr**
  ([#381](https://github.com/fraiseql/fraisier/issues/381)). `LocalRunner.run`
  defaults to `check=True`, so a refusing `fraisier scaffold` raised before the
  branch that assembles the diagnostic. Under the line "fix the underlying
  error below", the journal got `Command '[...]' returned non-zero exit status
  1.` and then nothing — no "environment production resolves to no host", no
  YAML error, no permission denial. The socket install path dropped the
  helper's stderr, which is where "command not allowed" lives. An unset
  `!envvar` webhook secret answered a bare 500 with an empty body on every
  delivery, because `ConfigurationError` is not a `ValueError`.

### Changed

- **A rollback whose restored version fails its health check now reports
  `rollback_failed`** (was `rolled_back` with `success=True`).
  `_finalize_rollback` ran the health check on the version it had just restored
  and discarded the answer, reporting "rolled back successfully" while nothing
  was serving. `rollback_failed` already means "an operator must act before
  anything is restarted", which is exactly the situation; the message names the
  restored SHA and the health URL so it is distinguishable from a rollback that
  itself failed. `fraisier rollback` exits non-zero on it. See
  `docs/failure-modes.md`, "Restored, But Still Down".

- **`deploy-daemon` accepts any environment name the renderer accepts.** It
  validated `environment` against the literal list
  `development`/`staging`/`production`, while the scaffold renderer accepts
  `[a-zA-Z0-9_-]+` and `trigger-deploy` validates against the config and
  forwards the name — so a fraise with a `preprod` environment had no working
  socket-activated route at all, its deploy-checker timer included. Both
  `project` and `environment` are now checked for the shape a status file name
  requires, which also rejects the path-traversal strings that used to be
  passed straight through.

- **A pre-flight validation failure returns a failed result** instead of
  raising out of `execute()`.

- **`DockerComposeDeployer` writes a status record.** It never wrote one; the
  daemon's blanket `success` write was the only record a compose fraise had on
  that path, and the webhook path left none at all.

## [0.69.0] - 2026-09-05

**One deploy was reading two versions of its own config.**

### Fixed

- **A deploy now acts on the same `fraises.yaml` it renders its units from**
  ([#376](https://github.com/fraiseql/fraisier/issues/376)). `APIDeployer`
  derived everything in `__init__` from a config dict its caller had captured
  **before** the checkout — the webhook reads it when the push arrives
  (`webhook.py`), a commit and minutes earlier. `execute()` then syncs the
  deployed commit's `fraises.yaml` to the server-side config path and
  regenerates *and installs* the units from that file (Step 1.5), and carried
  on reading the pre-checkout dict anyway.

  So the units on disk described the new configuration while the deploy ran the
  old one. Nothing errored, nothing warned, and `doctor` could not see it: its
  `pre_migrate_dump_writable` check (#317) compares the on-disk config against
  the *installed* unit, and by then both hold the new value. The divergence
  lived in a third place — the dict the deployer was still holding.

  Reported instance, production, in a single deploy: `pre_migrate_dump.output_dir`
  moved from a 15 GB-free filesystem to one with 81 GB, the installed unit got
  the new path, and the ~3.5 GB dump went to the old one. The deploy made
  *because* the old directory was filling `/` filled it once more. This fires
  exactly once per `output_dir` change — on the first deploy carrying it.

  Two more instances of the same shape, found while tracing rather than
  reported:

  - **`install.command`.** #279 deliberately re-bakes the install-helper
    allowlist from the synced file in that same Step 1.5, but the command
    actually executed (`mixins.py`, Step 2) was still the pre-checkout one.
  - **The migrations gate.** `execute()` runs migrations `if self.database_config`.
    A deploy that *added* a `database` block read `{}` and skipped the entire
    step in silence.

  The deploy now re-reads its settings from the synced file at the end of every
  config sync, which is the point where the units have just been rendered from
  it. That is what makes the invariant provable rather than incidental: one
  file, read by both. It is deliberately not gated on the change detection —
  when nothing changed the rebind is a no-op, and the guarantee should not rest
  on `_detect_config_changes` being right.

### Changed

- **Config keys that describe the *run* are held back from the refresh**
  (`RUN_ANCHORED_CONFIG_KEYS`). `fraise_name`/`environment` are what the fresh
  config is looked *up* by, so refreshing them would be circular;
  `app_path`, `git_repo`, `clone_url`, `repos_base`, `branch` and `git_commit`
  describe a checkout that has already happened, and moving them mid-deploy
  would migrate a tree this run never checked out; `deploy_user` is the identity
  the unit is already running as; `status_dir` already holds this run's status
  file.

  Relatedly, the refresh does **not** re-run `_init_git_deploy`, which resets
  `_previous_sha` — by then `_git_pull` has set it, and re-running that
  initializer would destroy the only record of what to roll back to. A test
  pins this specifically.

- **A refresh that finds nothing keeps the values already held, and warns.**
  The `(fraise, environment)` pair may legitimately be absent from the file on
  disk — a CLI run against a config elsewhere, or a test. Aborting would break
  those, and the stale read is exactly today's behaviour, so keeping it while
  naming the risk is never worse than not refreshing at all.

- **The pre-migration dump gate names its directory before writing to it.**
  The effective `output_dir` previously appeared only in the success line —
  after the dump, which on the reported database meant fifteen minutes and
  3.5 GB later. An operator watching a deploy that moves the dump directory can
  now see which one it resolved before the disk takes the hit.

### Known gaps

Named rather than implied, since a refresh that looks total but is not is worse
than one with a stated edge:

- `notifications` and `hooks` dispatchers are built once from the pre-checkout
  config, so a deploy that changes its *own* notification or hook configuration
  still dispatches through the previous one — while the hooks themselves now
  receive the refreshed config.
- `timeout` is read at the top of `execute()`, because the timeout window has to
  open before the sync that would refresh it.

### Removed

- A stray `MagicMock/…` directory, committed in April 2026 by a test that built
  a lock path out of a mock's `repr` and wrote it into the working tree, along
  with the `[tool.ty.src]` exclude that existed to hide it. The test that
  created it has since been fixed; only the artifact remained.

## [0.68.0] - 2026-09-03

**A half-restored schema was being accepted as a good one.**

### Fixed

- **The migration preflight no longer predicts against a schema that failed to
  restore** ([#373](https://github.com/fraiseql/fraisier/issues/373)).
  `PreflightDatabase.restore_schema` ran `psql -f` and trusted the exit code.
  Measured against a live PostgreSQL: that form **exits 0 when a statement in
  the file fails**, and carries on executing the rest of the file. So the
  return-code check passed on a partially restored schema, and the preflight
  went on to test pending migrations against a database missing objects the
  real target has.

  Both outcomes were wrong, in opposite directions, and neither said so:

  - a migration that would collide with an object the restore dropped on the
    floor **passed** preflight, and then failed on the real database after the
    deploy had already committed to it;
  - a migration depending on such an object **failed** preflight with an error
    that read like a migration bug, refusing the deploy for a reason that was
    not the real one.

  `restore_schema` now reads psql's errors instead of its exit code, and raises
  when any statement that could have changed the schema failed. The message
  names the failing line, its SQLSTATE and the server's text.

### Changed

- **A failed statement in the schema restore is now a hard abort, not a
  degraded result.** This is a deliberate behaviour change and it can bite: a
  deploy whose backup previously limped through a broken restore will now stop
  at the preflight instead of proceeding on a wrong prediction. The most likely
  trigger is a `CREATE EXTENSION` for an extension the preflight server does
  not have installed.

  Why abort rather than report `unverified`: a preflight's only product is a
  prediction, and a prediction made against a database that is not the backup
  is worse than no prediction — it is wrong in both directions and reads as
  authoritative. `_guard_against_empty_ledger` already refuses rather than
  degrades for exactly this reason, and the bypass already exists. A new
  `unverified` state would need every consumer to learn to read it before it
  protected anyone; a refusal that names the failing statement and points at
  `--skip-preflight` protects them today.

  To bypass: `fraisier db restore <fraise> <env> --skip-preflight`.

- **Dump-header `SET` statements are exempt, and that is not the same as
  `ON_ERROR_STOP=1`.** The obvious fix — adding `-v ON_ERROR_STOP=1` — aborts
  on the *first* error, which would include a header GUC the server does not
  recognise: `pg_dump` 18 emits `SET transaction_timeout`, which a PostgreSQL
  16 server rejects, and that is a newer client rather than a broken backup.
  Refusing those deploys would have been a regression. A session GUC creates,
  alters and drops nothing, and any consequence of one not taking effect (an
  unset `search_path`, an unset `check_function_bodies`) surfaces as its own
  statement failure further down — which is *not* exempt. Nothing else is
  tolerated. Both halves are pinned by tests against a live server.

- **Schema extraction now passes `--no-comments`.** `COMMENT ON EXTENSION`
  requires extension ownership and fails for a non-superuser. Comments cannot
  affect whether a migration applies, so the statements are dropped at
  extraction rather than allowed to abort a restore. Ownership and grants were
  already excluded by the existing `--no-owner --no-acl`.

- **The restore asks psql for `VERBOSITY=verbose` and pins messages to C**
  (`LC_MESSAGES`, `PGOPTIONS=-c lc_messages=C`). Verbose gives every error a
  SQLSTATE; the severity prefix the scan keys on is emitted in the *server's*
  `lc_messages`, so without pinning it a non-English server would have made
  every failure invisible again — the same bug, one layer down.

- **`tests/test_preflight_e2e.py` re-derived a URL helper, and got it wrong.**
  Its local `_replace_db_in_url` rebuilt the connection URL with `urlunparse`,
  which collapses `postgresql:///db?host=/run/postgresql` (empty netloc — a
  Unix socket URL) into `postgresql:/db?…`, which psql rejects. All ten tests
  errored on a socket-connected local run while passing in CI over TCP —
  another divergence of the kind [#370](https://github.com/fraiseql/fraisier/issues/370)
  set out to remove, hidden because CI only ever exercised the TCP path. It now
  calls `fraisier.dbops._url.replace_db_name`, which production already uses and
  which repairs the prefix. The duplication *was* the bug, again.

- Removed a stray `|||||||` merge marker left in the v0.56.0 section of this
  changelog.

### Verified

`FRAISIER_INTEGRATION=1` full suite against a live PostgreSQL: **5466 passed, 1
skipped** (baseline on `main` before this change: 5445 passed, 1 skipped, **10
errors** — the socket-URL defect above). The one skip is the deliberate
deploy-daemon epilog exemption, matching CI. `ruff check`, `ruff format
--check` and `ty check` all exit 0.

The defect and the fix are both pinned end-to-end against a real server: a
schema file whose middle statement fails now raises (it did not before — the
new test fails with `DID NOT RAISE` against the old code), a genuine
`pg_dump`/`pg_restore` round trip still restores clean, and an unrecognised
header GUC still does not abort.


## [0.67.0] - 2026-09-03

**The migration and its rollback ran in different directories.**

### Fixed

- **Every in-process migration runs in the project it belongs to**
  ([#371](https://github.com/fraiseql/fraisier/issues/371)). fraisier has two
  routes that run confiture migrations. The scaffolded shell one does
  `cd "${PROJECT_DIR}"` first (`db_deploy.sh.j2`). The in-process one held that
  invariant at exactly one caller, and the callers it missed included the half
  that runs when a deploy has already gone wrong.

  | in-process path | ran in the project? |
  |---|---|
  | `APIDeployer._run_strategy` → `MigrateStrategy.execute` | yes — since #10, when `app_path` is set |
  | `APIDeployer._rollback_database` → `MigrateStrategy.rollback` | **no** |
  | `cli/db.py` `db restore` → `RestoreMigrateStrategy.execute` | **no** |
  | `ConfitureMigrateStrategy.migrate_up` / `.migrate_down` | **no** — it received `project_dir` and ignored it |

  So a migration's `up()` resolved `db/schema/fn.sql` against the app, and the
  `down()` reversing that same failed deploy resolved it against
  `/home/<deploy_user>` — the `WorkingDirectory` the deploy unit happens to
  start in, which is not a decision anyone made about migrations. Same process,
  same file, two answers.

  The chdir now lives in `dbops/confiture.py`, below every caller, behind an
  explicit `project_dir` on `migrate_up`, `migrate_down` and `dry_run_execute`.
  `MigrateStrategy`, `RestoreMigrateStrategy` and `ConfitureMigrateStrategy` all
  carry it, fed from `app_path`. The invariant holds by construction instead of
  by a caller remembering.

  **`project_dir` is authoritative** — the directory the shell path changes into,
  passed by the caller. It is never derived from the config file's parent or the
  migrations directory's root: a derived anchor is a second source of truth that
  can disagree with the one the deployer already uses. A caller that names no
  project changes no directory; nothing is guessed.

  **On concurrency.** `os.chdir` is process-global, so the window takes a
  reentrant lock — reentrant because `migrate_up(pre_migrate_verify=True)`
  re-enters through `dry_run_execute`, and a plain `Lock` would deadlock that
  deploy. The lock serialises fraisier's *own* migrate windows; it cannot make
  the process cwd safe for unrelated concurrent code, and nothing short of a
  subprocess could. That is acceptable because nothing runs concurrently with an
  in-process migrate today — the webhook dispatches deploys as background tasks
  whose body blocks the event loop for the whole deploy, the deploy daemon's
  socket unit is `Accept=yes` (one process per connection), the CLI is
  single-threaded, and the one `ThreadPoolExecutor` in the tree runs subprocesses
  with an explicit `cwd=`. Each of those is a property a refactor could undo in
  silence, which is why the window relies on none of them.

### Corrected

- **v0.66.1's changelog said fraisier "drives confiture's `Migrator` in-process
  and never chdirs".** Traced for this issue, that is not so:
  `APIDeployer._run_strategy` (`deployers/api.py`) has chdir'd to `app_path`
  since #10, with a `finally` restore. The webhook deploy's *forward* migrate
  already ran in the app, and the `execute_file` failure described there could
  not have occurred on that path with `app_path` configured. The reported symptom
  was real; the account of which paths produced it was wrong, and the asymmetry
  it obscured is the more serious defect — a rollback resolving paths differently
  from the migration it reverses.

### Tests

- `tests/integration/test_migrate_cwd_integration.py` runs a real migration from
  a foreign working directory, up and down, with negative controls that fail
  without the fix. The migration reads its SQL with `Path(...).read_text()`,
  deliberately **not** `Migration.execute_file`: confiture 0.46 resolves
  `execute_file` against the migration's own project root, so a test written on
  it would pass whether or not fraisier held the invariant, and would keep
  passing after a regression. fraisier's own tree has no migration, which is why
  nothing pinned this before.
## [0.66.2] - 2026-09-03

**The ten tests that guard the preflight had never run.** Test and CI plumbing
only — no fraisier source changes.

### Fixed

- **`tests/test_preflight_e2e.py` now executes in CI**
  ([#370](https://github.com/fraiseql/fraisier/issues/370)). All ten of its tests
  skipped on every CI run since they were written, including every `publish.yml`
  run that gated a PyPI upload. They cover the confiture preflight `--against`
  path — the surface [#262](https://github.com/fraiseql/fraisier/issues/262)
  broke on, and the one the `fraiseql-confiture` cap exists to protect.

  The module resolved its admin connection from `FRAISIER_TEST_ADMIN_URL`,
  defaulting to a passwordless `postgres@localhost`. No workflow set that
  variable, and the CI service container runs as `fraisier` with a password, so
  the default was refused, `_pg_available()` returned False, and the
  module-scoped fixture skipped all ten — quietly, under a green check and a
  healthy-looking passed count.

  Resolution now goes through the shared harness in
  `tests/integration/conftest.py`, which already answers "is a PostgreSQL with
  createdb reachable, over socket or TCP" and reads the `FRAISIER_TEST_PG_URL`
  every workflow already sets. That is one discovery path for the whole
  integration suite instead of three, and it adds no new workflow variable to
  forget: the duplication *was* the bug. `FRAISIER_TEST_ADMIN_URL` still
  overrides when set.

### Changed

- **`FRAISIER_INTEGRATION=1` makes an unreachable database a failure, not a
  skip.** The variable is a caller saying a database is supposed to be here; a
  skip then means the harness failed to find what was provided, and it has to be
  loud. `pg_target` and the preflight `admin_url` fixture both route through the
  new `unavailable()` helper. Set in all three workflows, which also un-skips the
  two `test_rebuild_stamp_integration.py` tests that skipped everywhere.

- **The workflows are pinned by a test.** `TestWorkflowsCarryTheHarnessEnv` reads
  `.github/workflows/*.yml` and fails if a step that runs pytest drops
  `FRAISIER_TEST_PG_URL` or declares `FRAISIER_INTEGRATION` as anything but `1`.
  Nothing tied the suite's requirements to the workflows before, which is how a
  variable the tests read stayed unset in all three at once for months.

  Skip counts, v0.66.1 → here: CI **13 → 1**, the one being the deliberate
  deploy-daemon epilog exemption. Local and CI skip sets were disjoint, so no
  single automated run covered everything; now both cover the same set.

### Verified

Full suite against a `postgres:16-alpine` container mirroring CI exactly (TCP
only, `fraisier` superuser, password auth): **5423 passed, 1 skipped**. The ten
preflight tests pass there on their first-ever run. Two
`test_restore_matview_deferral.py` failures seen on that mirror were the local
host's PostgreSQL 18 client tools against a 16 server — `pg_dump` 18 emits `SET
transaction_timeout`, which a 16 server rejects — and not a code defect: a
matched client/server pair passes, and a runner ships 16 clients against the
16-alpine service.

## [0.66.1] - 2026-09-02

**A cap of ours was holding somebody else's fix.** A dependency ceiling only —
no fraisier source changes.

### Changed

- **`fraiseql-confiture` `>=0.38.0,<0.46` → `>=0.38.0,<0.47`**, lock at 0.46.0
  ([#368](https://github.com/fraiseql/fraisier/issues/368)). Third time a
  fraisier cap has held a downstream project on an old confiture after that
  project had already raised its own floor: the transitive cap wins, and says
  nothing while it does. "This project cannot install confiture X" is a
  fraisier symptom before it is anything else.

  What confiture 0.46.0 changes for us, and what it does not:

  - **Inert here.** The release headline — `migrate validate --idempotent` now
    reads SQL held in module constants, computed paths and reader helpers, and
    reports the new `status: "unverified"` instead of a green line for a call it
    could not read — reaches no fraisier code path, because fraisier never
    invokes that command. `confiture/core/error_codes.py` is byte-identical to
    0.45.0, so `EXIT_CODE_SEMANTIC_CLASS` (which `dbops/confiture_contract.py`
    imports live) and every exit-code classification are unchanged. No preflight
    file is in the 0.45.0→0.46.0 diff, so the `--against`
    `{ok,summary,issues[]}` parser and its 0/7 contract still hold.
    `confiture/exceptions.py` is unchanged, so the v0.65.1 audit of
    `str(ConfitureError)` propagation stands as written.
  - **Not inert.** `Migration.execute_file` used to resolve a relative path
    against the working directory alone; it now tries the migration's own
    project root first, then the migration's directory, then the cwd. fraisier
    drives confiture's `Migrator` **in-process and never chdirs**
    (`strategies/_confiture.py` and `strategies/_core.py` →
    `dbops/confiture.py`), and the deploy worker unit sets
    `WorkingDirectory=/home/<deploy_user>`, not the app path. So a consumer
    migration writing `self.execute_file("db/schema/fn.sql")` raised
    `FileNotFoundError` on the webhook deploy path and took the deploy down with
    it, while the scaffolded shell path — `db_deploy.sh` does
    `cd "${PROJECT_DIR}"` first — ran that same migration without complaint.
    Under 0.46.0 both paths name the same file. fraisier's own tree has no
    `execute_file` call, so nothing in this repository's behaviour or suite
    moves; the fix lands for consumers.

  The cap stays one minor wide rather than moving to `<1.0`. A wide cap is
  precisely what produced [#262](https://github.com/fraiseql/fraisier/issues/262),
  and the surfaces that have actually broken us — `Migrator`/`MigratorSession`,
  the preflight `--against` schema, `DatabaseRestorer`/`RestoreOptions`,
  `SchemaBuilder`, `Environment` — still carry no fraisier-side contract test.
  Only the exit-code table does. Widening belongs behind those tests.

## [0.66.0] - 2026-08-31

**The behaviour was right in all three; the account of it was not.**

Three open issues, traced to code. In each one fraisier did the correct thing
and then described it badly enough that the description was the defect:
[#364](https://github.com/fraiseql/fraisier/issues/364) took the right side of a
conflict and named the wrong one; [#365](https://github.com/fraiseql/fraisier/issues/365)
refused a deploy for a genuinely good reason and then dropped the request
without a trace; [#357](https://github.com/fraiseql/fraisier/issues/357) waited
for a deploy exactly as asked and then promised a live log stream it had already
made impossible.

Tracing two of them turned up a further defect each, neither reported.

### Fixed

- **`sync` names which branch's content is in the tree** (#364). Tier 3 printed
  `Auto-resolved ({target} holds source-derived content)` and then ran
  `git checkout origin/{source}`. Both halves are true — the target *is* holding
  a stale copy of source's content, which is exactly what makes taking source
  safe — but every sibling line in that loop names an outcome (`(source
  deletion)`, `(source revert)`, `(prefer-source)`) and this one named its
  justification. On a 27-file promote it read as "27 files of your outgoing
  changes were discarded" and cost a full audit mid-release.

  It now reads `Auto-resolved (took {source}; {target} held a stale copy of
  it)`: the outcome first, the evidence as the subordinate clause it always
  was. `_target_blob_is_source_derived` is **untouched** — same signature, same
  fail-closed returns, same call sites. The predicate was correct; only the
  sentence misled.

  Declined on purpose, so it does not look missed: #364's second suggestion asks
  to reserve "source-derived" for generated artefacts. The predicate does not
  mean that. It asks whether target's blob appears anywhere in source's history
  of that path — provenance, not generatedness — and hand-written files matching
  is the expected case and the safe one.

- **`--follow` shows the deploy's own log window** (#357). `--follow` implies
  `--wait`; `--wait` drains the socket to EOF; the daemon closes that connection
  only when the deployment is over. The `os.execvp` into `journalctl -f` sat
  *after* that EOF, so there was nothing left to follow — and `-f` implies
  `-n 10`, making the window the last ten lines of an already-exited unit,
  chosen by wherever the buffer happened to end. On the ~33-minute restore in
  #356 that is ten lines and then an idle terminal.

  It now runs `journalctl --since @<dispatch timestamp> --no-pager` after
  reporting the outcome, and on **both** outcomes: a failure is when the logs
  are most wanted and it showed none. What this gives up is stated in `--help`
  rather than papered over — it is not live, and the flag now means "show me
  what just happened". Forking a live follower is the only option that delivers
  a stream, and it costs two writers on one terminal plus a reap on five exit
  paths; that is its own design, not a line change.

- **A successful deploy under `--follow` exits 0** (#357, not reported).
  `execvp` **replaces the process**, so the status the caller received on the
  success path was journalctl's, not the deployment's — a host without
  journalctl, or a user who cannot read that unit's journal, turned a successful
  deploy into a non-zero exit. v0.64.0 fixed the failure direction and could not
  fix this one, because with an exec there is no "after". Dropping the exec
  fixes it for free.

### Added

- **A refused dispatch leaves a record** (#365). While a self-upgrade installs
  and drains, the webhook answers new dispatches with 503 + `Retry-After`. The
  back-pressure is right. The request being *gone* afterwards was not: no file,
  no row, nothing in `fraisier health` or `deployment-status` — the branch
  simply stayed undeployed and looked like one nobody had pushed, and a caller
  that does not special-case 503 records a generic failure indistinguishable
  from a deploy that started and failed.

  `<lock_dir>/.refused-dispatches` now holds one entry per
  `(fraise, environment)` the push would have deployed, and `fraisier doctor`
  gains a `refused_dispatch` check that warns while any entry stands and names
  the command that re-fires it. Shaped like `self_upgrade_record` because the
  requirement is the one #351 settled: **an entry is cleared only when a later
  deploy for that target succeeds** — never on read, never at startup, never by
  the `Retry-After` expiring. Clearing on a restart would mean the upgrade's own
  restart erased the record of what it displaced.

  Not cleared by a *failed* deploy, either: a deploy that ran and failed is a
  different fact, recorded elsewhere, and does not discharge "a request was
  dropped".

  Replaying the dropped dispatch automatically is deliberately deferred — it
  needs dedup by ref, a staleness rule, ordering across environments and a
  trigger point. The ledger is the input that work would need.

- **The self-upgrade says when it starts and when it ends** (#365). The spawn
  line is logged in the webhook process, so it reaches the journal; everything
  after it runs in a detached worker whose output goes to
  `/var/lib/fraisier/self-upgrade/` and never to the journal. And there was no
  completion line in *either* sink: `_run_upgrade` logged "requesting restart"
  and returned, so the last thing anyone saw was an intention, and its other
  exits said nothing about having ended at all.

  Every one of its nine exits now logs its outcome and elapsed time — pinned
  structurally, by a test that reads the function, because a tenth exit added
  later would otherwise return in silence and nothing would notice.
  `_send_restart`'s result is logged rather than only returned.

  The refusal WARNING carries the flag's age and points at that directory, and
  the 503 body gains `draining_age_s` beside `retry_after_s`. That age is the
  single most diagnostic number available at that moment: 40 seconds is a
  healthy upgrade, six hours is a corpse. It is the *only* thing that body
  gained — it goes to an unauthenticated caller, so no path, version or host
  detail belongs in it.

- **`sync --verbose`**, with counts by default. The five auto-resolve lines
  became one summary — `Auto-resolved 27 file(s): 24 stale target copies, 2
  fraisier-owned, 1 by --prefer-source` — and the per-file lines moved behind
  the flag. Tier 1 (fraisier-owned) is counted even though it printed nothing
  before: a total that silently omits a tier is the same class of misleading
  output as a line that names the wrong side.

### Changed

- **A `.draining` flag past its budget is ignored** (#365, not reported).
  `is_draining` was a bare `.exists()` with no age, owner or pid. The context
  manager unlinks in a `finally`, which covers a clean exit and an exception but
  not a `SIGKILL` or an OOM kill, and `_clear_stale_drain_flag` only fires when
  the webhook itself restarts. A worker lost *without* one left that host
  refusing **every** dispatch indefinitely, with one WARNING line — the same
  line a healthy refusal produces — as the only evidence.

  Past `webhook.self_upgrade_flag_max_age_s` (new, default **3600**: six times
  the 600s drain timeout, plus room for the install) the flag loses its
  authority and deploys resume. The guard is opt-in at the call site, so
  `drain_restart` and every other caller are unaffected.

  **Failing open here is the deliberate call.** If the budget is wrong, a deploy
  starts while an upgrade is mid-install — loud and recoverable. The alternative
  is a host that silently drops every deploy forever, which is neither, and is
  the failure that was actually reported. The flag file itself is left on disk:
  only its authority expires, the evidence stays, and clearing it remains the
  lifespan hook's job. A flag whose `stat()` raises is treated as present and
  un-aged — fail closed, never authorise a deploy on the strength of a file we
  could not read.

  Worth recording, because it decides which fix was right: the reporter's own
  timeline **rules a stuck flag out** for their incident. Environment A finished
  at `10:28:21`; the refusal for B came at `10:28:50`. That is the spawn, 29
  seconds earlier, doing exactly what it is supposed to. An upgrade genuinely
  was in flight and the refusal was correct — only the dropping of the request
  was not. Finding 3 came out of tracing that, not out of the report.


## [0.65.1] - 2026-08-30

**A cap is a pin, and this one was pinning somebody else.**

[#362](https://github.com/fraiseql/fraisier/issues/362). fraisier 0.65.0 capped
`fraiseql-confiture` at `<0.45`. confiture 0.45.0 shipped, and the cap — not
lockfile inertia — is what held downstream in place: `acme_backend`
raising its own floor to `fraiseql-confiture[ast]>=0.44.0` resolved straight
back to 0.44.x, silently, because a transitive cap wins over a direct floor and
says nothing while it does. Second time this has happened, after 0.38.1 → 0.44.0.

### Changed

- **`fraiseql-confiture>=0.38.0,<0.46`** (was `<0.45`), lock refreshed to 0.45.0.

  confiture 0.45.0 ([confiture #211](https://github.com/fraiseql/confiture/issues/211))
  appends the `resolution_hint` to `str(ConfiturError)`. Confiture computes that
  hint at 232 raise sites and, before 0.45.0, only its own Rich renderer and
  `--format json` envelope ever read it — every library consumer that renders an
  exception by its string form dropped it on the floor. That is the whole reason
  this bump is worth a release rather than a lockfile nudge: downstream,
  `parallel_rc=2` has four distinct causes (a wiped `/dev/shm/pg_test_ram`, an
  unmanaged test template, a template rebuild outrunning `pytest-timeout`,
  cross-session template contention), separable only by the traceback — which
  was discarding the very hint confiture had already computed.

  The one thing that could have broken here is fraisier matching on a confiture
  error *string*, since `str(e)` grew a `\nHint: …` tail while `e.message` kept
  the raw text. **Nothing does.** Every site that takes `str(exc)` off a
  confiture exception propagates it outward — `RestoreResult.error`,
  `MigrationResult.errors`, a `log.warning` — and the tests over those paths
  assert with `in`, never `==`, so the hint now rides along into fraisier's own
  output and no branch moves. Both machine-readable surfaces are untouched: the
  JSON envelope's `message` stays hint-free (confiture's `to_dict()` moved from
  `str(self)` to `self.message`, same content) and `envelope_error_code` reads
  `error_code`, while `classify_error` keyword-matches CLI stderr, whose text
  0.45.0 explicitly does not change. Verified, not assumed: 5335 passed / 7
  skipped, and the confiture integration suite run against a real PostgreSQL
  with `FRAISIER_TEST_PG_URL` set — 60 passed, **0 skipped**, because those four
  confiture tests skip themselves without it and a skip is not a pass.

- **The cap stays one minor wide, deliberately.** `<1.0` plus contract tests was
  considered and declined for now. A `<1.0` cap is exactly what produced
  [#262](https://github.com/fraiseql/fraisier/issues/262): environments resolved
  a confiture whose preflight `--against` JSON schema fraisier could not parse,
  `against_data.get("migrations", [])` returned `[]`, and a real exit-1 preflight
  failure was read as a pass. The exit-code table is contract-tested
  (`tests/test_confiture_contract.py`); the surfaces that actually broke — the
  preflight `--against` schema, `Migrator`/`MigratorSession`,
  `DatabaseRestorer`/`RestoreOptions`, `SchemaBuilder`, `Environment` — are not.
  Widening belongs behind those tests, not ahead of them, and `pyproject.toml`
  now records that reasoning where the next person to reach for the cap will
  read it.

## [0.65.0] - 2026-08-10

**Counting harder cannot see a restore that never ran.**

[#358](https://github.com/fraiseql/fraisier/issues/358) was filed against
v0.64.0's schema floor with a correct observation — a dump truncated inside its
data section restores a complete, empty schema, so no table-count floor of any
derivation can see it — and reached for row counts as the answer. Before
building that, we measured. The measurement changed the work.

The issue conflates two failures:

- **Partial data.** The schema arrived, the rows did not.
- **Non-actuation.** The pipeline never ran; staging keeps yesterday's database.
  Counts, floors and `pg_restore`'s exit are all *correct*, because nothing
  about the content is wrong. It is only old.

**Partial data turned out to already be caught, on both restore paths.** Against
a real PostgreSQL, a `-Fc` dump cut at 50%, 90% and 98% fails the restore every
time: `pg_restore` cannot read past the cut, writes a `pg_restore: error:` line
and exits non-zero, and confiture fails the section. That holds for `jobs > 1`
too, where `exit_on_error` is off — tolerating a non-zero *exit* is not the same
as tolerating an *error line*. The premise still holds exactly as #358 states it
(the table of contents parses, `verify_archive` returns VALID, the derived floor
is satisfied by an empty schema); it is the restore, not the checks around it,
that refuses. That is now pinned by a test rather than believed.

So the row-count manifest #358 asks for was **not built**. It exists only to
close the half that is already closed, it is the most expensive option on the
table — a producer, a consumer, snapshot skew against `pg_dump`'s own snapshot,
a tolerance band, and a three-valued case for every dump predating it — and it
would not have caught the failure that was actually reported.

**Non-actuation is the residual, and it is the #343 signature** ("success in 21s,
staging a day stale"). It is unreachable by counting: the cure is evidence the
heap was written *this run*.

### Added

- **A restore leaves a receipt proving it ran** (#358). The pipeline mints a
  token per run and writes it, with the backup's path and size, into a
  `fraisier.restore_receipt` table in the database it just restored — then reads
  it straight back and compares. A round trip through the database, not a
  variable the pipeline set and then trusted.

  The token is the whole mechanism. A restore that never ran leaves the
  *previous* run's receipt in place, so "a receipt exists" matches every time
  and proves nothing; `verify_actuation` therefore refuses to answer without a
  criterion — a run id, or a freshness window.

  Four-valued, following `ArchiveCheck`: `ACTUATED` is the only proof, `STALE`
  the only conviction, and `MISSING` (restored by hand, or by an older fraisier)
  and `UNVERIFIABLE` (no `psql`, no connection) say nothing in either direction.
  A receipt that could not be written **does not fail the restore** — it is
  bookkeeping written after every real check has already passed, and it is
  reported as *not verified*, never as verified.

  The table lives in a dedicated `fraisier` schema, not `public`: both floors
  guarding a restore count `relkind='r'` in one schema, so a bookkeeping table
  in `public` would quietly raise them, and a schema comparison would read it as
  drift. It needs no migration and no cleanup — the next restore's DROP+CREATE
  takes it with everything else.

  The receipt also records **which schema the run derived its floor for**
  (`floor_schema`). That is knowable at exactly one moment: `min_tables_schema`
  comes off the archive's table of contents during the restore and is configured
  nowhere, so a caller arriving the next morning has no archive and no key to
  read it from. Recording it is what lets the mtime cross-check ask about
  `tenant` on a host whose heaps are in `tenant`. NULL when the archive stated
  no floor — the reader falls back to `public`, the writer does not invent.

- **`database.restore.max_actuation_age_hours`** — how recently a restore must
  have rewritten the database, defaulting to 26h. Deliberately *not*
  `max_age_hours`, which answers a different question: how old the backup *file*
  may be. A 48h tolerance is reasonable for an input and uselessly loose for an
  outcome — on a nightly cadence it passes a staging database whose restore
  stopped running yesterday, which is the exact failure the receipt exists to
  catch. Two questions, two knobs.

- **`fraisier db receipt <fraise> <env>`** asks a database when a restore last
  rewrote it. This is the half that actually catches the reported failure: the
  pipeline's own read-back runs inside the process that did the writing, which
  proves the write landed but cannot prove a run happened — when the run does
  not happen, that code does not execute either. The durable row is what an
  independent caller interrogates the next morning.

  Three answers, three exit codes, so a monitoring timer can tell them apart:
  `0` rewritten inside the window, `1` stale, and **`3` not checked**. Not `0`,
  because a host that cannot check must not report what a host that checked and
  passed reports — that is `min_tables=0`'s silent hole moved into monitoring.
  Not `1`, because a missing `psql` should not page the way a stale staging
  database does.

- **`--check-heap`** reports relation-file mtimes, the check #358 names. Opt-in
  and advisory: it needs superuser or `pg_read_server_files`, which managed
  PostgreSQL commonly refuses, and autovacuum moves mtimes after a no-op — a
  false *pass*, never a false fail. It corroborates the receipt and never moves
  the exit code. When the two disagree both are printed; "the receipt says today
  and the heap says last week" is something an operator wants told, not
  something the tool should settle silently.

  It inspects the schema the receipt names, so `--heap-schema` is an override
  rather than a thing the operator must remember. Defaulting it to `public` on
  a host whose heaps are in `tenant` would find no base tables and return
  UNVERIFIABLE — silence, precisely where the check is most wanted, and the same
  `public`-vs-`tenant` mismatch v0.64.0 removed from the floor.

### Fixed

- `_pg_cmd` accepts stdin, so `psql`'s `:'var'` binding is usable at all. `-c`
  hands its string to the server unread, so the variables were never
  substituted; only input psql lexes itself gets them. Found by a test that put
  a quote in a backup path.

- **The tests carrying this release's guarantee did not run in CI.** The
  integration harness discovered PostgreSQL over a unix socket only; every
  workflow provides one as a service container over TCP with no socket shared
  into the runner. So the fixture skipped, and the nine tests proving a
  truncated dump fails the restore and the nine proving the receipt round-trips
  through real SQL reported green without executing — a check that could not
  fail visibly, one layer above the code this release is about. Discovery now
  takes `FRAISIER_TEST_PG_URL` first and builds per-database DSNs over either
  transport, and the discovery itself is pinned by unit tests that always run.

- **The receipt write is one transaction.** Its script deletes the standing
  receipt before inserting the new one; run as separate statements, a failure
  between the two committed the delete and left the table present and empty —
  which reads as `MISSING`, a database claiming no run has ever written it.
  Worse than the truth, and now impossible: `psql -1`, with `ON_ERROR_STOP=1`
  still deciding that a failure is a failure.

### Notes

- **The docstrings that were wrong are corrected.** `dbops/restore.py` and
  v0.64.0's CHANGELOG both said a truncated dump was an open hole. The floor
  cannot see one — that part was right — but the restore fails on it anyway.
- **The rollback template carries no receipt.** It is taken before `migrate up`
  and the receipt is written after, so a database rolled back onto it reads
  `MISSING`. That is correct: after a rollback it is not the state any completed
  run produced, and `MISSING` says *not proven* rather than *stale*.
- No confiture change and no version floor: the receipt is entirely fraisier's.

## [0.64.0] - 2026-08-10

**An outcome nobody could receive.**

`trigger-deploy --wait` printed `ok Deployment triggered successfully` and exited
0 in **7 seconds** for a nightly staging restore whose real runtime is ~33
minutes. The wrapping systemd unit recorded a clean exit. Staging silently stayed
a day stale, and it was found only by comparing relation-file mtimes — row counts
on a stale database are correct.

The reported defect was the `--wait` guard, and it is real. But reading the
source turned up something larger and stranger: **the result channel has never
existed.** `deploy-service.j2` sets `StandardInput=socket` under an `Accept=yes`
socket, so fd 0 *is* the accepted client connection — and it also sets
`StandardOutput=journal`, so the `print()` carrying the machine-readable result
went to the journal instead. Those three lines have been unchanged since socket
activation was implemented in April.

So the 7-second incident is not a race that produced an empty response. It is the
*only* response that transport could ever produce, observed on a run short enough
for someone to notice. Every `--wait` deploy in this project's history — success,
failure, crash, all of them — read an empty response and took the
fire-and-forget branch.

This is the sixth instance of v0.61.0–v0.63.0's heading — *work that could not
fail visibly*. The previous five destroyed or omitted the reporter. This one is
worse: the reporting channel was never connected. So the invariant, not the site:

> **A caller that asked for an outcome receives one, or an error — never a report
> of an outcome that could not have arrived.**

[#343](https://github.com/fraiseql/fraisier/issues/343)'s restore half is the
same invariant against a database, narrowed to what a table count can actually
prove:

> **A restore reports success against the schema the archive says it carries, not
> against a floor nobody configured.**

**Order matters here, and the phases exist to enforce it.** Making `--wait` refuse
to invent an outcome is only an improvement once an outcome can reach it. Shipped
alone against today's units, it would have turned *every* `--wait` deploy —
including the successful ones — into an exit 1. Nightly units that currently lie
would have started failing outright.

### Fixed

- **The daemon's result reaches the connection that asked for it**
  ([#356](https://github.com/fraiseql/fraisier/issues/356)). `deploy_daemon`
  writes its JSON result to the accepted socket on fd 0, and keeps writing it to
  stdout as well, so the journal holds the record it has always held and the
  documented `echo '{…}' | fraisier deploy-daemon` pipe form is untouched.
  `StandardOutput=journal` stays — it is deliberate (#72 Bug 2: `systemd` 255
  versus Debian 12's 252) and flipping it would have put Rich-styled prose on the
  wire ahead of the JSON, trading an empty response for an unparseable one.
- **All seven terminating paths report, not two.** Empty stdin, an exception
  while reading stdin, an unparseable request, a project mismatch and an
  exception out of `execute_deployment_request` each printed prose and exited 1
  having written nothing machine-readable at all. #356 attributed the empty
  response to #349 killing the unit; #349 was one trigger out of six, and the
  other five are ordinary control flow. Each now names its own reason.
- **A departed peer cannot change the outcome.** `deploy-checker` fires
  `trigger-deploy` with no `--wait` and closes in milliseconds, so half an hour
  later the daemon writes to a socket whose peer is long gone. Unhandled, that
  `BrokenPipeError` would raise *after* a successful deployment and take the
  unit's exit code with it — inverting the bug rather than fixing it. The write
  is wrapped, logged, and cannot touch the exit code.
- **`--wait` reports the outcome it received.** An empty response is an error
  naming both causes and the remedy for each; an unparseable response is an error
  too, where it used to print a yellow warning and then the success line — the
  same lie in a quieter voice, since a warning is not an exit code. Without
  `--wait`, nothing changes: the caller never asked.
- **`--follow` is bound by the same invariant.** It implies `--wait`, drained the
  result off the socket, and then exec'd into `journalctl` *before* looking at
  it — exiting with journalctl's status, which says nothing about the deploy. It
  now reports the outcome first and follows the logs only for a deployment that
  succeeded. It still exec's `journalctl` only once the recv loop has drained —
  that is, once the deploy is already over — so it follows nothing live; that
  second oddity is untouched here and tracked as
  [#357](https://github.com/fraiseql/fraisier/issues/357).
- **`min_tables_schema` is forwarded to confiture**
  ([#343](https://github.com/fraiseql/fraisier/issues/343)). It was defaulting to
  `public` while the count could describe any schema. The host that reported #356
  keeps its heaps in `tenant`, so this is the half that makes an archive-derived
  floor safe rather than a guaranteed false failure on a perfect restore.

### Added

- **A restore proves its schema arrived** (#343). `verify_archive` already ran
  `pg_restore --list` and then discarded the table of contents; it now counts the
  `TABLE DATA` entries **per schema** from output it already had in memory — no
  second invocation. The count becomes the floor confiture enforces *before*
  migrations, because the TOC describes the archive, so the database that must
  satisfy it is the one before `migrate up`. A shortfall fails the restore.

  This closes a hole `min_tables` only *declared*: it defaults to `0` and the
  strategy's floor is `if cfg.min_tables > 0`, so in the default configuration
  nothing counted anything and a near-empty restore exited 0 with a yellow note.

  **What it does not do, stated plainly because the CHANGELOG must not imply
  otherwise: it does not prove the data arrived.** A dump truncated inside its
  data section restores a complete, empty schema and passes any count —
  `dbops/restore.py` has said so in its own docstring the whole time. Relation
  mtimes, which is how #356 was found, remain the check for stale-but-intact
  data. That hole stays open as
  [#358](https://github.com/fraiseql/fraisier/issues/358).

  *Corrected in v0.65.0: the floor indeed cannot see a truncation, but the
  restore fails on one regardless — `pg_restore` errors and exits non-zero, on
  both the serial and parallel paths. The hole #358 really leaves open is a
  restore that never ran, which v0.65.0 closes with an actuation receipt.*
- **`doctor deploy_result_channel`** finds hosts that cannot answer (#356).
  Making `--wait` honest means every host whose deploy unit still runs a
  pre-v0.64.0 fraisier now fails `--wait` — and that skew is the *normal* upgrade
  order, not an edge case: the CLI replaces itself via self-upgrade while the
  deploy unit's binary changes only when someone re-runs a scaffold install. The
  check reads the **installed** units, finds every service whose `ExecStart=`
  runs `deploy-daemon`, and asks that binary its version. Three-valued, following
  `ArchiveCheck`: `fail` for a stale binary, `warn` for one it could not
  interrogate — the deploy user's binary is routinely unreadable by whoever runs
  `doctor`, and "I could not ask" is not "this host is broken" — and `skip` when
  there was nothing to look at.

### Upgrading

Reinstall the deploy units on every host, or `--wait` will exit 1 there:

```bash
fraisier scaffold && sudo fraisier scaffold-install --yes
fraisier doctor          # deploy_result_channel lists anything still stale
```

Hosts that never pass `--wait` are unaffected.

## [0.63.0] - 2026-08-09

**An install that killed the deploy that asked for it.**

When a deploy synced a changed `fraises.yaml`, it regenerated and installed the
scaffold *in process*, and `install.sh` then ran
`systemctl restart <project>-webhook.service` — SIGTERMing the very process
running the deploy. The webhook does not exit while a deploy is in flight, so
systemd's 90-second stop timeout expired, the process was SIGKILLed, and the
deploy died mid-flight. **Any change to `fraises.yaml` failed its own deploy,
deterministically**, and reported as "timeout waiting for deployment" — which
reads as slow rather than killed.

This is v0.61.0 and v0.62.0's theme once more — *work that could not fail
visibly* — with the reporter itself destroyed. So this release states the
invariant rather than patching the site:

> **Nothing fraisier installs may terminate the work that asked for it, and work
> that starts must end in a record.**

[#351](https://github.com/fraiseql/fraisier/issues/351) turned out to be the same
invariant one level up, so it ships here too: a failed self-upgrade left the tool
venv half-removed and every entrypoint dangling, reported only to a file nothing
reads. Where #349 was an install destroying the deploy that asked for it, #351
was fraisier destroying *itself* and staying quiet about it. The reach extends
accordingly:

> **A tool that replaces itself must leave a working tool, and must say so.**

### Fixed

- **`install.sh` no longer restarts a unit that hosts a deploy while a deploy is
  in flight** ([#349](https://github.com/fraiseql/fraisier/issues/349)). Every
  such restart now goes through one seam, and a test asserts nothing bypasses it
  — with a meta-test proving the guard can fail, because a tree-scanning guard
  that silently matches nothing is indistinguishable from a passing one.
- **The deploy sockets were the same bug, unreported.** There are *two*
  deploy-hosting units, not one: the webhook, and a deploy socket's
  `<stem>@N.service` instance running `fraisier deploy-daemon`. The generated
  deploy service carries `Requires=<its socket>`, and systemd propagates an
  explicit restart of a required unit to its dependents — the identical
  mechanism behind the scaffold-install-helper self-restart race guarded since
  v0.47.0. Routing them through the seam costs nothing: those restarts exist
  because a *first-time* install wipes `/run/fraisier/`, and a first-time
  install is by construction a state with no deploy in flight.
- **The declaration reaches `install.sh` on every path.** The existing
  `FRAISIER_VIA_SCAFFOLD_INSTALL_HELPER` marker only exists on the helper-socket
  path; the subprocess fallback runs `install.sh` as a child of the deploy, where
  the restart kills the whole cgroup just the same. The deploy now declares
  itself in the socket request payload *and* in the subprocess environment, and
  `fraisier scaffold-install` re-states it as `install.sh --deploy-in-flight` —
  `sudo` resets the environment, and that was the one hop that mattered. The
  helper honours only a literal JSON `true`, mapped to a fixed variable name: the
  request reaches a daemon running as root.
- **`install.sh` also probes the deployment locks itself**, so the decision does
  not rest on a claim it cannot check. The probe opens existing lock files
  read-only and never creates one — a root-owned lock file is one the deploy user
  cannot reopen for writing. An unevaluable probe resolves to "no deploy is
  running", loudly and deliberately: the authoritative signal is the caller's
  declaration, which is never unevaluable, and a backstop that cannot run must
  not block the manual re-bake that is the documented remedy for a stale unit.

### Added

- **A deferred restart is a debt, and the deploy pays it.** Skipping the restart
  alone would leave the webhook on its previous unit — old `ReadWritePaths=`, old
  `Environment=` — so a `fraises.yaml` change adding an environment would make
  the *next* deploy fail on a read-only filesystem. That is the "rendered ≠
  installed" class v0.57.0 and v0.58.0 were about. The units are recorded in
  `<deployment.lock_dir>/.deferred-restarts`, and at the end of the deploy a
  detached worker raises the `.draining` flag, waits for the locks to release and
  restarts over the systemctl-helper socket — the same sequence the self-upgrade
  path already used, now shared rather than duplicated.
- **A `deferred_restarts` doctor check.** An entry is cleared only when its
  restart succeeded, so anything left is visible: a timed-out drain, a unit the
  helper refuses (it allowlists services, not sockets), or a deploy run by
  `deploy-daemon`, whose detached worker can die with its per-connection cgroup.
  That bound is written down rather than implied.
- **A killed deploy leaves a record.** `DeploymentStatusFile` gains
  `owner_pid`, `owner_boot_id` and `owner_invocation_id`. The kernel releases the
  flock when a deploy is SIGKILLed, so the *lock* recovered from the kill while
  the record did not: it sat at `deploying` forever and `fraisier status` painted
  it blue with a growing elapsed time, indistinguishable from a deploy that was
  working. The webhook now reconciles orphaned records at startup — the restart
  that kills a deploy is itself what brings the reconciler up — into a new
  terminal state **`interrupted`**, which is in `FAILURE_STATES`.
- `interrupted` is deliberately not `failed`: the deploy's own failure path never
  ran, so nothing rolled back, `version.json` was not restored, and the tree may
  be half-deployed. `owner_invocation_id` is not used to decide liveness; it is
  recorded so an operator can recover the dead deploy's journal with
  `journalctl _SYSTEMD_INVOCATION_ID=<id>`.
- **A self-upgrade that does not land says so, and does not make it worse**
  ([#351](https://github.com/fraiseql/fraisier/issues/351)). `uv tool install
  --force` removes before it verifies, so an install that failed partway left the
  tool venv half-removed — `bin/` gone, `lib/` intact — and every
  `~/.local/bin/fraisier*` symlink dangling, including the one the webhook unit
  names in `ExecStart=`. The running process outlived its deleted binary, so
  `is-active`, the health check and the version endpoint all looked normal; the
  damage surfaced only at the next restart, as 203/EXEC.
  - The worker now **resolves its own unit's entrypoint after the install and
    refuses the restart when it does not resolve** — on a zero rc as well as a
    non-zero one, because success is not proof. Restarting at that moment would
    turn a latent problem into an outage: the process running is the only working
    fraisier left on the host.
  - A failed upgrade is recorded in
    `<deployment.lock_dir>/.self-upgrade-failure`, **cleared only when a later
    upgrade lands**, and reported by a new `self_upgrade_failure` doctor check.
  - A new **`unit_entrypoints`** doctor check asks the question from the other
    end: every installed unit's `ExecStart=` fraisier binary must exist and be
    executable. It takes no config — the units on disk are the input — and it
    does not care how the host got there, so it catches a machine that is already
    in this state today.
- **Both detached workers were mute, and that had a one-line cause.** Neither
  `webhook_self_upgrade` nor `deferred_restart` configured logging, so Python fell
  back to `logging.lastResort` — WARNING level, straight to stderr — and every
  `log.info` was dropped, including the line naming the command about to run. The
  deferred-restart worker was additionally spawned onto `DEVNULL` for both stdout
  and stderr, so even its warnings were unrecoverable: the ledger recorded *that*
  a debt went unpaid and nothing recorded *why*. Both now route through one named
  seam, with a guard test asserting every `python -m` worker uses it.

### Changed

- **Units are only reinstalled and restarted when their bytes changed.** Both of
  the reporter's failing changesets edited `ship:` definitions and touched
  nothing reaching the webhook unit, so most `fraises.yaml` edits now restart
  nothing at all — and a rollback that reinstalls the previous config cancels its
  own debt.
- `read_status` ignores keys it does not know. A self-upgrade puts two fraisier
  versions on one host by design, and `DeploymentStatusFile(**data)` turned a
  field added by the newer one into a `TypeError` that took `fraisier status`
  down with it.
- Output is louder in the same direction as v0.62.0: every deferral prints the
  unit and the signal that caused it, every unchanged unit says it was skipped,
  and a restart that *does* happen announces that it terminates whatever is
  running inside the unit — so a deploy killed by an older host still names its
  cause in the journal.
- **confiture is tracked through 0.44** (`fraiseql-confiture>=0.38.0,<0.45`,
  [#262](https://github.com/fraiseql/fraisier/issues/262)). The `<0.39` cap was
  holding consumers on 0.38.1 with nothing behind it: the migrate/build/preflight
  surface fraisier consumes is unchanged across 0.38→0.44, and 0.44's
  `CREATE OR REPLACE` change is gated on a `window_safe` flag fraisier never
  reads, so it cannot alter deploy behaviour here. The upper bound stays, because
  its job is to prevent silent drift onto a *future* schema change.

### Upgrade notes

Nothing here adds or removes units, and a host that never changes `fraises.yaml`
during a deploy behaves exactly as before. Hosts that do will see their
config-changing deploys succeed for the first time, followed by a webhook restart
once the deploy finishes rather than during it. Run `fraisier doctor` after
upgrading: a unit deferred and never restarted is now reported instead of
silently running an old configuration.

Upgrading will also pull confiture forward from 0.38.x to 0.44.x. Nothing in
fraisier's behaviour changes with it — the full suite passes unmodified against
0.44.0 — but the resolved version moves, so a host that pins its own confiture
should check that pin.

`fraisier doctor` gains two checks worth running once after upgrading.
`unit_entrypoints` reports `fail` if any installed unit names a fraisier binary
that no longer resolves — a host whose earlier self-upgrade failed is already in
that state, and will not restart until it is repaired. `self_upgrade_failure`
reports the upgrade that left it there, if one did.

## [0.62.0] - 2026-08-08

`fraisier ship` decided whether a `triggers:` check ran by diffing the **working
tree**. A changeset that is already committed leaves a clean tree, so the
changed-file list was empty and **every** triggered check was skipped — with no
output at all, because the skipped checks were filtered out before the only code
that prints.

The reporter had 12 triggered checks and a changeset touching 6 files under
`db/`. Four ran: exactly the four with no `triggers:` at all. Among the silent
ones was the gate blocking a schema change with no migration — the check
specifically protecting migrate-only production.

Committing before `ship` is not exotic. `git add --update` stages only tracked
files, so a changeset adding a new file must be committed by hand; and a check
that inspects committed history only passes once the work is committed. Together
there was no working-tree state in which such a check both ran and passed.

This is v0.61.0's theme in the tooling rather than on a host. That release was
about units that could not fail visibly; this is a check that could not be seen
*not* to have run.

### Fixed

- **Triggered checks see committed changes** (#346). The changed set is now the
  **union** of `merge-base(HEAD, base)..HEAD` and the working-tree diff — not a
  replacement, because checks deliberately run *before* `git add --update`, so
  uncommitted work must keep counting. Untracked files stay out: `ship` already
  fails outright on untracked files under `db/migrations/`, so the dangerous case
  is covered without letting a scratch file run unrelated checks.

- **"I could not tell" no longer means "nothing changed".** `_get_changed_files`
  returned `[]` both when git failed and when nothing had changed, and `[]` was
  read as *skip*. So a failed git invocation silently disabled every gate. The
  changed set is three-valued now, and an undetermined one runs **every**
  triggered check. Same rule as `db restore`'s lock ("a lock that cannot be
  evaluated is an error, not a skip") and v0.61.0's `ArchiveVerdict.UNVERIFIABLE`.

- **`--pr-base` reaches trigger evaluation.** `ShipPipeline` was built from
  `ShipConfig` alone, and the CLI's resolved base only ever went to the
  version-race check — and only when `--pr` was passed. So `ship --pr-base dev`
  evaluated triggers against a different base than the PR it was about to open.

- **The base is never the current branch.** `_assert_no_version_race` resolves
  `pr_base or current_branch` and is right to, but the same fallback is fatal
  here: on an already-pushed feature branch `merge-base(HEAD,
  origin/<current-branch>)` is HEAD, so the diff is empty and the bug is
  reproduced by the fallback meant to fix it. Resolution is
  `--pr-base`/`ship.pr_base` → `origin/HEAD` → undetermined, and a test pins that
  the current branch is not used.

- **The changed set is computed once per run**, not once per check. It was called
  from inside the per-check predicate, so N triggered checks meant N `git diff`
  subprocesses.

### Added

- **A skipped check says so** — the part that let the bug live. The issue's own
  words: *the failure is silent, which is the worst part; a skipped check is
  indistinguishable from a passing one in the output.* Twelve checks collapsing
  to four would have been noticed the first time it happened.

  ```
  note could not determine changed files (no ship.pr_base configured …) — running all 2 triggered check(s)
  skip schema-gate — no file matched db/** (vs origin/main, 3 file(s) changed)
  pass ruff (0.4s)
  ```

  The reason names the patterns, the base and the changed-file count, which is
  what distinguishes "correctly skipped" from "skipped because the base was
  wrong". `PipelineResult.skipped` carries them separately from `results`:
  deliberately **not** a `CheckResult` with `success=True`, since anything
  summing results would count a skip as a pass — the conflation this release is
  about. A forced run under an undetermined base is announced too, once per
  phase, because a check running for a reason nobody can see is how the next
  person concludes `triggers:` does not work.

- **The `ship:` block is documented** — `checks:`, phases, and `triggers:` were
  not documented anywhere. The new section states what the changed set is, how
  the base resolves, and that patterns use `fnmatch` semantics where `*` crosses
  `/`, so `db/*` matches `db/migrations/001.sql`. That over-matches rather than
  under-matches, so it is left as it is: tightening it would stop a check that
  fires today, which is a regression in the direction this release is fixing.

### Rollout

Nothing here touches a host, a systemd unit or a database. The whole surface is
`fraisier ship`'s local pre-commit behaviour, so upgrading changes nothing until
the next `ship`.

**A repo using `triggers:` will run more checks than it did**, which is the fix.
Two consequences worth expecting:

- **A check that has not run in a long time may fail.** The honest reading is
  that it was never passing — this release did not break it, it stopped hiding
  it. That is the case the reporter hit: the gate protecting migrate-only
  production had been skipped every run.
- **Runs are louder.** Every skipped check now prints a line. A run that skips
  ten checks gains ten lines; a run that used to look short and green now shows
  why it was short.

If the undetermined note appears on every run, set `ship.pr_base` or run
`git remote set-head origin -a`.

Closes #346

## [0.61.0] - 2026-08-08

Four issues, one shape: **work that could not fail visibly.**

`install.sh` had always copied three timer pairs to every host and enabled
none of them. That was never a decision anyone recorded — it was the absence
of one, and it is why **all three pairs were broken and nobody could tell**.
A unit that never starts cannot fail visibly.

The received-corpus path had the same property from the other direction. A
dump arrived on a host and nothing between its arrival and its restore ever
asked whether it was a dump: `keep_minimum` counted files without reading
them, the restore dropped the database three steps before it first opened the
archive, and no one watched the disk the corpus lived on. Each gap was
invisible because the thing that would have reported it was the thing missing.

v0.60.0 reached the edge of both. It added `Disposition.TIMER` for #339's
retention units and had to explain, in three places, why the classification
applied to those and not to the timers already on every host; and it recorded
three non-goals rather than leaving them implied. Writing either down forced
the questions they were deferring.

**Nothing starts on upgrade, and a good dump restores exactly as before.** The
three timer families are switched by `scaffold.systemd.timers`, every one
defaulting to off. What changes is that inertness is *declared* rather than
accidental — and that a restore now refuses an unreadable dump before it
destroys the database that dump was meant to replace.

### Fixed

- **Two units could never have executed** (#341). `deploy-checker.service`
  and `restore-staging.service` each set `ProtectHome=true` while their
  `ExecStart` was `/home/{deploy_user}/.local/bin/fraisier` — the uv-tool
  install path that `ProtectHome` makes unreachable. Every firing would have
  been an exec failure. `deploy-service.j2` has carried a comment explaining
  precisely this since #72; these two contradicted it, and a hardening test
  listing `ProtectHome=true` as *required* pinned the contradiction in place,
  so the unit that could never run had a green test calling it correctly
  hardened.

- **`backup.service` was not loadable at all**, which the issue did not know.
  Its `ExecStart` read `{{ scaffold.output_dir }}/backup.sh` and rendered
  `scripts/generated/backup.sh` — a relative path, which systemd refuses. It
  was the last template still reading `scaffold.output_dir`, the CWD-relative
  *local render and review* path; #283 moved every other server-side path to
  `scaffold.state_dir` and missed this one. With an absolute `output_dir` the
  same defect renders as a path that exists only on the machine that ran
  `fraisier scaffold`. No template may read `scaffold.output_dir` now, and a
  test says so.

- **`backup.service` could not start on a host without `/var/backups/{project}`**
  — every host, since nothing created it. `backup.sh` opens with
  `mkdir -p "${BACKUP_DIR}"`, which reads as the script provisioning its own
  directory and cannot be: systemd builds the mount namespace *before*
  `ExecStart` and refuses to start a unit whose `ReadWritePaths=` target is
  missing, so the script never ran to create it. The grant is now `-`-prefixed
  and the directory is a `PathManifest` entry, created and owned like every
  other managed path.

- **The deploy checker did not check.** Every `ExecStart` passed `--force`,
  which skips `is_deployment_needed()` — the deployed-vs-latest comparison the
  unit exists to perform — so each firing redeployed every fraise and
  environment unconditionally. Compounding it, `health.deploy_poll_interval_seconds`
  defaulted to **5**: a plausible number for polling a socket, and an
  implausible one for a timer that git-fetches every fraise on the host. It
  now defaults to 60, and an explicit value is still honoured as written.

- **One unreachable deploy socket stopped the whole host being polled.**
  `trigger-deploy` exits 1 on a missing or refused socket, and an un-prefixed
  failure in a `Type=oneshot` unit aborts every later `ExecStart`. Each
  per-environment line is now `-`-prefixed: polling one environment must not
  depend on another being reachable.

- **`fraisier validate` crashed on a bad `scaffold:` section instead of
  reporting it.** `_collect_all_validation_errors` force-traverses every
  Stage-2 section so one run names them all, and `scaffold` was never in its
  list — unnoticed because nothing under it raised. `scaffold.systemd.timers`
  is the first thing that does, and without this a typo'd timer name escaped
  the traversal and surfaced as an unhandled `ValidationError` from inside
  `_check_deploy_user`, replacing every other check's output with a stack
  trace. Found by smoke-testing the new config surface end-to-end rather than
  by a test.

- **`host_gate()` matched nothing for an unconditional artifact**, found by
  this release's own new golden case. It rendered `_env_active ""` when an
  artifact carried neither fraise nor environment, and the effect was that
  switching a timer family **on** *removed* its copies from the install plan.
  It survived because every loop called the macro directly except `plain` —
  the only one that ever passed such an artifact — which wrapped it in a local
  `{% if artifact.environment %}` instead. The macro's own docstring says it
  exists so those loops "cannot drift apart on which predicate an artifact
  deserves", and one had drifted away from it.

- **A restore destroyed the database before it read the dump** (#343). The
  `restore_migrate` strategy stopped the service, terminated every backend and
  dropped and recreated the database — and only *then* handed the file to
  `pg_restore`. The two earlier steps that look like validation are not:
  `find_latest_backup` sorts by mtime and the age check compares mtime to a
  cutoff, so neither opens the file. A dump `pg_restore --list` rejects in
  under a second therefore cost the staging database it was meant to replace,
  which is the #339 incident exactly. The archive is now read at a new step
  before the service is stopped, and an unreadable one aborts with
  `pg_restore`'s own stderr.

  Deliberately outside both preflight escapes: `--skip-preflight` and
  `preflight.enabled: false` do not skip it. An emergency restore may
  reasonably skip *migration* validation; it may not skip "is this a file
  `pg_restore` can read", because that is the check standing between a corrupt
  dump and a live database. Preflight would not have caught it anyway — it
  extracts the **schema**, and a dump truncated inside its data section has a
  complete header, TOC and schema, so preflight passed on precisely the corpus
  that would fail.

- **The table-count hand-off claimed a check that was switched off** (#343).
  `restore_backup` passed `min_tables=0` into confiture's `RestoreOptions`
  under a comment saying the strategy validated the count itself "after
  `migrate up` (step 10), so confiture skips its own min-tables check". Step 10
  is `if cfg.min_tables > 0` over a value that defaults to `0`, so in the
  default configuration **neither** side validated and a comment said one did.
  The floor is forwarded now, and an absent floor is stated on the console
  instead of covered for.

  This is the release's other instance of the same lesson: a hardening test
  listing `ProtectHome=true` as *required* pinned a unit that could not exec
  because of it, and a hand-off comment asserted a guarantee by naming a
  disabled check. Both read as evidence and were not.

- **`keep_minimum` protected the corrupt file first** (#342). It exempted by
  index into an mtime sort, and a dump still being written is the newest entry
  in the directory — so the floor's first act was to protect it, and with a
  stalled producer it held that slot while every readable dump aged out around
  it. "The newest three are safe" reads like a validity guarantee; it was a
  count. A dump that contests a floor slot is now read with
  `pg_restore --list`, and one that fails does not hold a slot.

  The limit is exact, and narrower than it is tempting to claim: **no readable
  dump is removed that the old floor would have kept**, and anything newly
  removed is both unreadable *and* already past the retention window. The
  unreadable dump does lose the exemption it used to hold — that is the point —
  and an unreadable dump still inside the window is still kept.

- **A receiving host had no disk guard at all** (#344). `check_disk_space`
  existed and ran on the host that *produces* a dump; a host that receives a
  corpus by rsync had nothing, and #339's first cause was
  `/backup/production` on the destination growing until the disk filled.
  Retention bounds a corpus in the steady state and that is not the same as
  watching a disk — the policy can be correct while something else on the
  volume grows, and `keep_minimum` deliberately refuses to delete below its
  floor.

### Added

- **`scaffold.systemd.timers` (#341)** — three booleans, all defaulting to
  `false`:

  ```yaml
  scaffold:
    systemd:
      timers:
        backup: false           # nightly pg_dump | gzip -> /var/backups/{project}
        deploy_checker: false   # poll each fraise/env, deploy when the branch moved
        restore_staging: false  # nightly staging restore from the production backup
  ```

  `false` classifies the pair `PLAIN` — copied and inert, as today. `true`
  classifies it `TIMER`, which install.sh's existing sequence installs and
  enables, so switching a family on is a classification change rather than a
  new code path in the installer. An unknown name or a non-boolean value is a
  config error naming it: ignoring an unknown key is how an operator comes to
  believe they enabled a nightly backup that never runs, and coercing a truthy
  string is the same failure pointing the other way, since YAML reads bare
  `yes` as a boolean but quoted `"yes"` as a string.

  Keys are stable identifiers, deliberately not the rendered unit filenames —
  a filename derived in a second place is the drift #323, #325 and #337 each
  closed.

- **`install.sh` reports what it did not start.** An "Installed and not
  enabled" block, beside the existing app-managed and known-gap reports,
  naming each copied timer and the line that enables it.

- **`fraisier doctor` gains `inert_timers`**, always `pass`. Every family off
  is a configured state, not a fault, and a check that warns about a
  deliberate choice on every run becomes wallpaper. What it adds is that the
  state is legible: nothing previously distinguished "copied and running"
  from "copied and never started".

- **A rendered-unit sweep** (`tests/test_rendered_unit_sanity.py`). No unit may
  pair `ProtectHome` with an `ExecStart` under `/home`; every `ExecStart` must
  be absolute; none may point into the local render directory. Asserted over
  **every** rendered `.service` rather than the three that were wrong, and over
  rendered output rather than template text — both broken `ExecStart` values
  were assembled from a Jinja variable, so no grep over the `.j2` files finds
  them.

- **Two golden matrix cases**, `timer_families_off` and `timer_families_on`.
  The matrix had no config declaring `restore_migrate`, so the restore-staging
  pair had never appeared in the golden plan at all, and no case enabled a
  timer. The `host_gate` bug above is what that omission was hiding.

- **`fraisier.dbops.archive.verify_archive` (#342, #343)** — one answer to "is
  this a readable pg_dump archive", read by the restore path, `backup prune`
  and `doctor`. The producing side's TOC check now routes through it too, so
  there is one implementation and a test rejects a second `pg_restore --list`
  call site.

  The answer is **three-valued**, and that is the load-bearing part. A host
  whose job is to hold dumps may have no PostgreSQL client tools, so
  `UNVERIFIABLE` is its own verdict and is never treated as "the dump is bad" —
  one caller deletes files on that reasoning and another refuses to restore.
  `ArchiveCheck.is_bad` is `INVALID`-only, and a tree-wide test rejects any
  `verdict != VALID` comparison in code so the safe reading stays the only one.
  Same rule `db restore` already applies to a lock it cannot evaluate.

  The file header is not the check: a dump truncated mid-transfer still carries
  the `PGDMP` magic, so reading five bytes proves nothing.

- **`backup.environments.<env>.retain[].min_free_gb` (#344)**, optional. On the
  entry rather than under `backup:` because a threshold is a property of a
  volume and each entry names its own directory; two corpora on different disks
  need different numbers. **Absent means no threshold** — which every config
  written before this is — so the default upgrade path gains information and no
  new failure.

- **`fraisier doctor` gains `backup_corpus_free_space` (#344).** Fails below a
  declared threshold naming free space and the floor, passes above it, and
  passes with no threshold *while saying none is set*. A `retain[].dir` that is
  not a directory fails — already the #339 shape. A volume whose free space
  cannot be read is `skip`, never `pass`.

- **`backup prune` reports two new conditions on stderr**, both exiting 0: a
  dump that was refused a floor slot, and a corpus volume below its threshold.
  A non-zero exit would convert either into a failed unit and stop the pruning
  that is the one thing that might still help — the same reasoning as the
  existing stalled-producer warning. The `--json` report carries an `invalid`
  list per entry, documented as an **overlay**: every path in it also appears in
  exactly one of `removed`/`kept`/`exempted_by_minimum`, so summing all four
  double-counts the corpus.

- **`dbops.backup.free_space_gb`**, the single free-space measurement;
  `check_disk_space` reads it. A test rejects a second `shutil.disk_usage`
  caller and caught one immediately — the new doctor check's first draft reached
  for it directly, which is how the producing and receiving sides came to
  disagree in the first place.

### Changed

- **`restore-staging` is installed** and is no longer an `UNINSTALLED_GAP`
  (#341). Its units render only where a fraise declares
  `database.strategy: restore_migrate` on a staging-named environment, so
  installation was already gated by intent; firing nightly is not, and stays
  behind the knob. `_KNOWN_GAPS` is now empty — the classification stays, since
  it is the honest label for the next artifact rendered, needed and reached by
  no installer, and its tests synthesise a gap rather than depending on one
  existing. A test that only passes while a bug exists disappears with the bug.

- **`doctor`'s `scaffold_artifact_coverage` goes `warn` → `pass`** on a
  `restore_migrate` tree, which has warned in every release until now.

- **The v0.60.0 pins changed shape rather than disappearing.**
  `test_existing_timers_are_still_not_enabled` asserted the
  retention-only asymmetry as permanent; it now asserts the rule that replaced
  it — a timer is enabled if and only if a config asked for it — across the
  golden matrix, plus the delta between two otherwise identical configs.
  #339's retention pair still fires with no knob: a retention unit that does
  not run reproduces the incident it was built to prevent.

- **`docs/doctor.md`'s catalog is complete, and a test keeps it so.** It listed
  10 of 16 registered checks, and #344 would have made it 10 of 17. Fixed here
  rather than deferred: documentation describing a subset reads as describing
  the whole, which is the same defect class as a unit nothing enables. The test
  compares the catalog against `DOCTOR_CHECKS` in both directions.

- **Retention tests declare their dumps' validity.** Eleven floor tests wrote
  stub bytes into files, so the real `pg_restore` calls them invalid — meaning
  they would have asserted all-invalid semantics on a machine with
  `pg_restore` and all-valid semantics on one without it. An
  environment-dependent retention test is the argv-dependence flake class PR
  #306 removed, so the fix is to stop depending on the environment.

### Not fixed, and why

- **The 21-second run in #343 is still unexplained.** Two defects on that path
  are fixed and neither required the reporter's journals. What the journals
  would settle is which of them the reporting run actually hit, so #343 stays
  open on that question.

  One hypothesis is disposed of: the issue suspects `--skip-if-locked` letting
  a "someone else is doing it" exit read as "it is done".
  `file_deployment_lock` acquires with `fcntl.LOCK_EX | fcntl.LOCK_NB` and
  raises on the first `BlockingIOError`, so that path exits in milliseconds and
  prints `Skipping restore:` while doing it. 21 seconds means real work
  happened. Also worth recording: `db restore` has **no `--wait` flag**; the
  reproduction to ask for is the `systemctl start --wait` invocation of the
  generated unit.

### Rollout

**Re-scaffold and re-install on every host**, both halves and in that order:
`fraisier scaffold && sudo fraisier scaffold-install --yes`. `install.sh` bakes
in the hashes of the artifacts it installs and refuses a tree from a different
render.

**By default nothing starts and nothing new is deleted.** Every pre-existing
case in the golden install plan gained exactly three lines — creating
`/var/backups/{project}` — and lost none. No `systemctl enable` line moved. A
restore of a readable dump runs the same steps in the same order with the same
exit code, and a prune of a readable corpus removes exactly what it removed
before.

Cases where behaviour does change:

- **A restore of an unreadable dump** now fails before the service is stopped
  and before the database is dropped, where it used to fail after. This is the
  change the release exists for.
- **A prune of a corpus containing an unreadable dump past its retention
  window** removes that dump, where the floor used to protect it, and protects a
  readable one in its place.
- **A host with no `pg_restore`** loses nothing: both new checks report that
  they could not run and proceed. Retention behaves exactly as before, because
  unverifiable dumps spend floor slots normally.
- **A host where an operator hand-enabled `backup.timer`.** The unit goes from
  refusing to load to running a nightly `pg_dump | gzip` at 03:00. That is the
  unit finally working, and it is also the first time that host writes to
  `/var/backups/{project}`. Its retention is `backup.sh`'s own 30-day window
  with a floor of 3 per database — **not** #339's `retain:` policy, which
  describes a corpus this host *receives*. A host can want both; they do not
  interact.
- **A host where an operator hand-enabled `deploy-checker.timer`.** It goes
  from failing to exec on every tick to a real poll — deploying only when the
  branch has moved, every 60s rather than every 5s unless
  `deploy_poll_interval_seconds` is set explicitly.
- **A host where an operator hand-installed the restore-staging pair.**
  `scaffold-install` now owns those two files and will overwrite them.

`/var/backups/{project}` is created on every host, including ones that enable
no timer — it is a global managed path with no owning environment, like
`/opt/fraisier` and `/var/lib/fraisier`. It is empty until a backup runs.

Nothing in this release requires a config change. `scaffold.systemd.timers` and
`min_free_gb` are both opt-in, and both default to the behaviour a host already
has.

## [0.60.0] - 2026-08-08

Retention for a backup corpus a host **receives**. A destination that is
rsync'd a nightly dump has no fraise producing it, so nothing on that host
knew the corpus existed and nothing pruned it; the unit meant to was
hand-written in the consuming repo, installed by nobody, and checked by
nothing until the disk filled.

Built on v0.59.0 rather than beside it: the config surface is keyed by
environment, and after #336 that predicate means "a fraise **on this host**
declares this environment". The same YAML that would have inherited a
cross-install bug one release ago is correctly scoped here with no migration
and no grandfathered key.

**Purely additive on live hosts.** A config with no `retain:` block renders
exactly what it rendered in v0.59.0 — the golden install plan gained 109 lines
and lost none.

### Added

- **`backup.environments.<env>.retain` (#339).** The first validated structure
  under the top-level `backup:` key, which every other consumer reads raw.
  Each entry declares a directory, a glob, a retention window, a floor and a
  schedule; `name` defaults to the directory basename and `user` to
  `scaffold.deploy_user`. Two entries in one environment may not resolve to
  the same name — that is a config error naming both, never a silent rename.
  An environment no fraise declares is rejected at config load rather than
  rendered into units that would be copied, gated and never fire.
- **`fraisier backup prune --env <env> [--name] [--dry-run] [--json]`.** The
  command an operator runs by hand on the destination, and the one the
  rendered timer invokes. Every "nothing to do" case exits non-zero: an
  unknown `--name`, an environment with no policy, a `dir` that is not a
  directory. A corpus kept alive only by its floor produces a WARNING on
  stderr and exits 0 — a stalled producer must be visible without also
  putting the timer in `failed`.
- **`Disposition.TIMER`** — `PLAIN` plus `systemctl enable --now`, after the
  units are on disk and systemd has re-read them. `install.sh` copies timers
  and enables none of them, so a retention timer filed as `PLAIN` would be
  rendered, installed, hashed, drift-checked and never run: the incident's own
  failure mode reproduced inside the system built to prevent it. Applied to
  the retention pair **only** — `backup.timer` and `deploy-checker.timer` stay
  copied-and-inert, pinned by a test and by the golden plan, because enabling
  `backup.timer` on upgrade would start a legacy `pg_dump | gzip` on every
  existing host as a side effect of a retention fix. Tracked in **#341**,
  which also records that two of those units would fail 203/EXEC today if they
  were enabled (`ProtectHome=true` hides the `~/.local` binary their
  `ExecStart` names).
- **`fraisier doctor` reports declared corpora and whether anything prunes
  them.** `scaffold-diff` reports a missing retention unit for free — the units
  are fraisier's now, so they are in the artifact manifest.
- **`naming.retention_unit_names(project, env, entry)`** — one authority for
  the pair's names, written before the second call site rather than after the
  third. That is #337's lesson, applied rather than only shipped.

### Changed

- **`cleanup_old_backups` returns `CleanupOutcome`, not `list[str]`.** The
  three tuples partition the corpus: `kept` would have survived with no floor,
  `exempted_by_minimum` survived only because of it. Keeping them apart is
  what makes `floor_was_load_bearing` — "the producer has stalled" — knowable
  at all; it cannot be reconstructed from a list of deletions. No compatibility
  shim; the one in-repo caller moved.
- **`cleanup_old_backups(..., dry_run=True)`** selects exactly as a real run
  does, containment guard included, and deletes nothing. A parameter rather
  than a candidate list rebuilt in the CLI: a preview derived from a second
  implementation of "what expires" previews something else.
- **The pre-migration dump gate keeps the newest dump** (`keep_minimum=1`). A
  deliberate behaviour change on live hosts, in the safe direction — it deletes
  strictly less. That dump is the migration's rollback point; expiring it
  leaves a migration with nothing to fall back to.
- **`backup.sh` keeps a minimum too.** Its prune was
  `find … -mtime +N -delete`: time-based, no floor, on the producing host.
  The floor is per database, not per directory — one shared count would keep
  three of whichever name sorts last and none of the others. `BACKUP_DIR` now
  honours `FRAISIER_BACKUP_DIR`, which is also what lets a test run the real
  script.
- **`fraisier backup` is a command group.** `fraisier backup <fraise> -e <env>`
  is unchanged: anything that is not a known subcommand routes to
  `backup run`. A fraise named after a subcommand is reachable as
  `fraisier backup run <fraise>`.

### Fixed

- **`scaffold-diff` aborted for any non-root caller.** Its orphan scan called
  `Path.exists()` unguarded, and `exists()` swallows only
  ENOENT/ENOTDIR/EBADF/ELOOP — EACCES is re-raised. `/etc/sudoers.d` is mode
  0750 root:root, so the whole diff died with `PermissionError` before
  reporting a single missing unit. `_compare_files` already guarded its own
  `exists()`; this loop did not. Found because #339 relies on that command
  reporting. Predates #339 and affected every artifact, not just retention.

### Not covered

Stated so they are not assumed closed. This release closes the retention hole;
it does not close the validity hole.

- **Nothing verifies a dump a host receives (#342).** `keep_minimum` counts, it
  does not validate — and a partially transferred dump is the *newest* by
  mtime, so the floor's first act is to protect it.
- **`db restore --wait` reported success in 21s for a failed restore (#343).**
  From #339's tail; journal excerpts offered by the reporter.
- **No disk-space guard on a receiving host (#344).** The incident's first
  cause. Retention bounds a corpus in the steady state; it does not alarm.

## [0.59.0] - 2026-08-08

One theme: a fact has one authority. A host's answer to "which artifacts are
mine?" was keyed on the environment *name*, discarding which fraise declared
it, so two fraises putting the same name on different servers made each host
install the other's units. The path the unit-installer socket listens on was
derived independently in three places. Both now have exactly one writer.

**One behaviour change on live hosts:** a host stops installing a neighbour's
units. The ones already installed are reported, never removed — see
`--prune-foreign` below.

### Fixed

- **Host scoping is by `(fraise, environment)`, not by environment name
  (#336).** `iter_environment_servers` walked past the declaring fraise and
  threw it away, so `machine_env_map` — the map `install.sh`'s gate reads —
  could only answer "does any fraise anywhere declare this name?". A config
  with `api` on box-a and `worker` on box-b, both under `production`, made
  each box install the other's app service, deploy socket and template
  service, and create and chown the other's `git_repo` and `app_path`.

  `install.sh` now carries two predicates. `_scope_active <fraise> <env>`
  gates what one fraise owns: app services, deploy sockets, install-helper
  pairs, nginx vhosts, and the managed directories those live in.
  `_env_active <env>` gates what no single fraise owns: the unit-installer
  helper is one per `(project, environment)` by design (#240), and the
  postgresql logging conf is per environment. Two rather than one because
  forcing the second kind through a fraise-keyed gate would mean inventing an
  owner for it — which is how a second host authority gets born.

  **A config declaring `server:` in the global `environments:` section is
  unaffected.** That declaration has no owning fraise and correctly binds
  every fraise using the name; only per-fraise `server:` declarations become
  fraise-scoped. Seven of the ten cases in the golden install-plan matrix are
  byte-identical across this change.

  Three other consumers were keyed the same way and moved with it: `doctor`'s
  hosted-trees check (which would otherwise have reported a correctly scoped
  webhook unit as broken for not granting a neighbour's trees), `setup`'s
  environment filter — which creates users, chowns trees and *enables* units —
  and `fraisier status --server`.

- **The unit-installer socket path is written once (#337).** The socket unit's
  `ListenStream=`, the path `scheduled-install` probes, and the path the
  webhook's auto-install probes were three independent copies of the same
  formula. All three read `naming.unit_installer_socket_path`, as does the
  `--socket-path` help text that stated the default a fourth time. Both
  consumers degrade quietly when the socket is absent, so drift here never
  crashed — it just stopped auto-installing. No rendered output changes.

### Added

- **`scaffold-diff` and `doctor` report foreign units.** A host mis-scoped
  before #336 still has its neighbour's units on disk, enabled, possibly
  serving traffic. Both surfaces now name each one with its owner —
  *"installed here, owned by fraise X which does not run on this host"* — and
  neither touches it.

- **`fraisier scaffold-install --prune-foreign`** disables and deletes them,
  for an operator who has read the report. Never a default: `install.sh` does
  remove stale pre-0.7.1 socket units, but those carry a name fraisier itself
  assigned under a superseded scheme, while a neighbouring fraise's unit is
  another application's service. Stopping it as a side effect of a routine
  `scaffold-install` would be an outage on exactly the configs #336 describes.
  The prune re-derives ownership rather than trusting its caller's list and
  refuses any unit whose owner resolves to this host.

- **`cleanup_old_backups` takes `keep_minimum` and `match`** (#339, request 1).
  The prune was purely time-based, so a stalled producer aged an entire corpus
  out at once. `keep_minimum` exempts the newest N by mtime *before* the age
  test, which is what makes "the newest 3 survive" true in the only case that
  matters — when all of them are already past the cutoff. `match` scopes the
  glob, so full and slim dumps sharing a directory can expire on different
  clocks.

### Changed

- **`cleanup_old_backups` returns `CleanupOutcome`, not `list[str]`.** The
  three tuples partition the corpus: `kept` is within retention and would have
  survived with no floor at all, `exempted_by_minimum` is past the cutoff and
  survived only because the floor held it back. `floor_was_load_bearing` reads
  "nothing survived on its own merits" — the stalled-producer signal, which is
  only knowable at prune time and cannot be reconstructed from a list of
  deletions. No compatibility shim; the one in-repo caller moved.

- **The `pre_migrate_dump` gate keeps the newest dump.** It now prunes with
  `keep_minimum=1`: that dump is the rollback point for the migration the gate
  is about to allow, and expiring it in the same breath leaves that migration
  with nothing to fall back to. Deletes strictly less than before.

## [0.58.0] - 2026-08-04

v0.57.0's coverage assertion found four artifacts that were rendered and
installed by nothing, and reported them rather than fixing them. This release
fixes all four. It also closes the directory half of #325's host gating — the
units were filtered by host, the directories they live in were not — and gives
ruff's version one place to be pinned instead of three.

Nothing here is a new capability. Each entry is a unit that has always been
rendered and has never reached a host.

### Fixed

- **`backup.service` was never installed, and `backup.timer` has always
  activated it.** The timer carries no `Unit=`, so systemd activates the unit
  with its own stem. `install.sh` copied the timer and not the service, so
  every firing hit a unit that was not there. The set it was missing from was
  named `_PLAIN_TIMERS` — named for what happened to be in it, which is how a
  timer came to be listed without the service it activates. It is now
  `_PLAIN_UNITS` and its comment states the pairing rule.

- **The alert unit `backup.service` fails into was never installed.**
  `backup.service` declares `OnFailure=fraisier-{project}-backup-alert@%n.service`
  and the renderer writes that template unit; no installer ever copied it. A
  missing `OnFailure=` target does not fail loudly — systemd logs that it could
  not enqueue the job — so the one failure the alert exists to announce was the
  one that went out silently. Installed unconditionally, matching how it is
  rendered: it is referenced by a unit that is itself unconditional. The pin
  reads `OnFailure=` out of the rendered `backup.service` and asserts the
  manifest installs *that* name, rather than checking a filename twice.

- **The deploy checker was rendered under a name its timer never activates.**
  `deploy-checker.timer` carries no `Unit=` either, so systemd looks for
  `deploy-checker.service`. The renderer wrote it as `poll-deploy.service`, at
  the scaffold-tree root rather than under `systemd/` — a name the timer never
  looks for, in a directory the installer never copies from. Two independent
  ways to miss.

  The unit is **renamed**, not retargeted with `Unit=`. For a host already
  running the timer the two are not equivalent: renaming leaves the installed
  timer correct and lands the fix by the presence of one file, while
  retargeting requires the timer to be replaced *and* daemon-reloaded *and*
  restarted, so a half-applied install leaves it pointing at a unit that is not
  there — the state being fixed, now harder to see because the tree looks
  current. Nothing is orphaned: no installer ever placed `poll-deploy.service`
  on a host.

- **`scaffold-install` now installs the unit-installer socket that
  `scheduled-install` requires.** `scheduled_install` refuses to apply unit
  diffs when the helper socket is absent and tells the operator to run
  `fraisier scaffold-install --yes` to bootstrap it. `scaffold-install` had no
  line for these units at all. Each side pointed at the other; neither
  installed anything. Webhook-driven auto-install of new units for
  `type: scheduled` fraises therefore returned early on every host, logging a
  warning that named a socket and a bootstrap command that had never installed
  it.

  The install sequence is #279's re-bake, for #279's reason rather than by
  analogy: the `.service` bakes its `--allow` allowlist into `ExecStart` as
  argv, so a running instance keeps the *old* allowlist and `enable --now` is a
  no-op on it. Copy, daemon-reload, **stop** the stale-argv `.service`, then
  enable and restart the `.socket` so the next connection re-execs with the new
  argv — `_run_strict` throughout, because a half-applied re-bake otherwise
  surfaces as a "not allowed" deep inside a later deploy. It is kept as its own
  disposition rather than folded into `helper_rebake`: same shape, different
  driver — one helper per environment versus one per (fraise, environment) —
  and sharing the disposition would let a manifest query start matching units
  that block does not install.

  `naming.unit_installer_unit_names()` joins `deploy_socket_name` as the sole
  authority for these unit names; the renderer that writes the files and the
  manifest that installs them were two independent derivations of one name.

- **`install.sh` no longer provisions other hosts' directories.** It iterated
  every managed path in `fraises.yaml` and `mkdir`/`chown`ed each one
  unconditionally, so a production-only host created the dev host's `git_repo`
  and `app_path`. The units were host-filtered; the directories those units
  live in were not — #325's shape, one layer down. Empty and wrongly present,
  they read as a half-provisioned environment on a box that should carry no
  trace of it, and they are chowned to the deploy user, so they also granted
  the write access the gating was meant to withhold.

  `ManagedPath` gains `environments` and the directory block gates on
  `_env_active` — the same authority the artifact installs already use. No
  third resolver: the environment names come from the config walk that produced
  the path. `environments` is a tuple rather than a single name because paths
  deduplicate by location, so an environment claiming a path an earlier one
  already claimed is folded in rather than dropped; gating on whichever was
  seen first would leave a shared directory uncreated on a host running only
  the other. Paths no environment owns — `/opt/fraisier`, `/var/lib/fraisier`,
  the config dir — carry an empty tuple and stay unconditional.

- **CI lints with the ruff the repo pins.** Both lint jobs ran
  `uv pip install ruff` with no constraint, so CI linted with whatever ruff had
  been released that morning while pre-commit used its own pinned rev and
  `uv.lock` a third version — 0.16.1, 0.16.1 and 0.16.0 at the time. The same
  disagreement the artifact manifest exists to prevent, one layer out. The
  `ruff-pre-commit` rev is now the sole authority and both workflows read it,
  erroring if it cannot be read rather than silently falling back;
  pre-commit.ci autoupdate keeps it current without a second edit. `publish.yml`
  is the one that mattered: an unpinned ruff on a release gate can fail a
  release on an upstream formatter change nobody chose.

### Known limitations, now tracked rather than latent

- **Host scoping is by environment *name*** (#336). `get_environments_for_server`
  returns environment names and discards which fraise declared them, so two
  fraises using one environment name on different servers each look active on
  both hosts, and each host installs the other's units and creates the other's
  directories. This predates this release and affects units and directories
  identically — gating directories neither introduced it nor could fix it,
  since the fix is to scope by (fraise, environment) and that changes which
  units live hosts install.
  `test_host_scoping_is_by_environment_name_not_by_fraise` states it and fails
  the day it stops being true.

- **The unit-installer socket *path* is still derived in three places** (#337) —
  `cli/scheduled_install.py`, `deployers/scheduled.py`, and the socket unit's
  `ListenStream=`. Same drift class as the unit *names* fixed here; the path
  has no authority yet.

- **`restore-staging.service` / `.timer` remain declared gaps, on purpose.**
  Both halves are uninstalled, so nothing fires into a missing unit — unlike
  the four closed here, this case is self-consistent. What it *should* do is a
  decision, not an oversight, and `_KNOWN_GAPS` names it so `install.sh` and
  `doctor` keep reporting it.

### Rollout

**Re-scaffold and re-install on every host** — that is what applies these
fixes. `fraisier scaffold && sudo fraisier scaffold-install --yes`. Both halves
and in that order: `install.sh` bakes in the hashes of the artifacts it
installs and refuses a tree from a different render.

**The two timer fixes take effect only where an operator enabled the timer.**
`install.sh` copies `backup.timer` and `deploy-checker.timer` and has never
enabled either. On a host where neither is enabled, nothing here starts
anything that was not already running — the units simply become correct for
whenever they are enabled. On a host where an operator *did* enable one, every
firing has been hitting a unit that was not there, and from this release hits
the service.

**Directories already created on the wrong host stay.** `install.sh` never
removes anything; the gate only stops new ones being created. They are empty
and owned by the deploy user, so they can be removed by hand after confirming
they are empty — check before removing, since the gate does not distinguish a
directory it wrongly created from one that acquired contents since.

**The unit-installer fix is what makes the documented bootstrap true.**
Operators told to run `fraisier scaffold-install --yes` to get webhook
auto-install working on a `type: scheduled` fraise can now do exactly that; the
socket has never been installed by that command before.

## [0.57.0] - 2026-08-03

Closes #323, #324, #326, #328, #331. One bug class, at the root: **two
components that must agree about the same fact were written separately and
drifted.** #325 (v0.56.0) was the first instance anyone chased to the bottom;
these are the rest, plus the structure that makes a sixth instance fail at
render time instead of on a production host.

### Added

- **The artifact manifest — `fraisier scaffold` now records what it wrote, and
  who installs each piece** (#323). `render()` always knew exactly what it
  produced and then discarded that knowledge, leaving three components to
  reconstruct it by hand: sixteen hardcoded names in `install.sh.j2`,
  `get_install_mapping()`, and `scheduled_install`'s directory scan. Every bug
  in the "rendered ≠ installed" class lived in that gap.

  The manifest mirrors `PathManifest` — already the single source of truth for
  managed *paths* — and extends the idiom to artifacts. Each artifact declares
  a **disposition**, and the manifest **routes; it does not execute**. The
  install sequences are not uniform and the non-uniform ones are load-bearing:
  the #279 re-bake must `cp` → `daemon-reload` → *stop the .service* →
  `enable` + `restart` the .socket in that order, because `enable --now` is a
  no-op on a running unit; the systemctl-helper must `daemon-reload` *before*
  restarting or the stop phase wipes `/run/fraisier`. A generic executor would
  discard the reasoning that makes those correct, so each keeps its
  hand-written, commented form. Only `plain` artifacts are installed
  generically — and that is the block where custom-named units used to fall
  through.

  **The load-bearing part is the coverage assertion**, not the generic install.
  Every rendered file must classify; an undispositioned artifact is a hard
  error naming the file and listing the dispositions to choose from. A new
  artifact cannot be rendered and then installed by nobody. It fires at render
  time and in `fraisier doctor` — `install.sh` runs on a live host mid-deploy
  under the self-upgrade dynamic, so the deploy-time check is the *backstop*,
  never the discovery mechanism.

- **`install.sh` refuses a scaffold tree it does not describe.** Each
  artifact's sha256 is baked into the generated installer. Without this the
  drift merely moves up a level, with the installer faithfully installing files
  nobody described — #323's triage found exactly that, v1.141.0-era rendered
  units in an app repo shadowing the current render. Verification is a
  preflight pass over the whole tree: checking inside each copy would install
  whatever sorted first and refuse midway, leaving the host half-converted
  between two renders, on the one tool you would use to recover.

- **`install.sh` states the boundary it used to leave silent** (#323). It now
  ends by naming the units `fraisier scheduled-install` owns — with their
  source tree and the command that installs them — and the artifacts that are
  rendered and installed by nothing, each with the consequence. The two
  installers still cover disjoint sets, from genuinely different source trees;
  what changes is that neither is silent about it. A wildcard install over the
  scaffold dir was rejected: that directory accumulates, so a wildcard promotes
  a leftover file into an installed unit — #325's failure mode generalised.

### Fixed

- **Four artifacts were rendered and installed by nothing**, found by the
  coverage assertion and now tracked rather than silent: `backup.timer` is
  installed and, having no `Unit=`, activates a `backup.service` that
  `install.sh` never copied; `deploy-checker.timer` likewise activates
  `deploy-checker.service` while the rendered file is named
  `poll-deploy.service` and written to the tree root; the backup-alert unit
  referenced by `OnFailure=` reached no host; and `scheduled_install` requires
  a unit-installer socket while telling operators to run
  `fraisier scaffold-install --yes`, which has never installed it. They are
  reported by `install.sh` and by `doctor` with what each one breaks.

- **An nginx vhost without an explicit `server_name` was never installed.**
  Three components computed the vhost filename independently and the
  installer's copy omitted the project prefix: the renderer wrote
  `{project}_{fraise}_{env}.conf` while `install.sh` looked for
  `{fraise}_{env}.conf`. Behind a `[ -f ]` guard that made it a silent skip —
  rendered, not installed, nothing said so. The formula now lives in one place
  and both sides read the same manifest entry. Found by this bundle's own
  coverage work, and pinned by a golden matrix case.

- **Every installed artifact is verified, not just the generically-copied
  ones.** The sudoers fragment, both helper socket pairs, the #279 re-bake
  units and the nginx vhosts each guarded their own copy with `[ -f ]`, which
  on its own is a silent skip — the shape of #325. The preflight now covers
  every artifact the manifest says is installed, including the webhook unit
  checked against the hash of the file selected for *this* host. Previously a
  webhook unit that was present but **stale** passed unnoticed: v0.56.0 caught
  a missing one, not a wrong one.

- **Version bumps refresh `uv.lock`** (#328). `ship` and `version bump` rewrote
  the version in `pyproject.toml` but never re-locked, so every release commit
  of a uv-managed project shipped a lockfile whose own `[[package]]` entry was
  one bump behind. Any later bare `uv run` then re-locked mid-command and
  dirtied the tree, which `fraisier sync` aborts on — hit twice on
  acme_backend on 2026-08-03 alone. `refresh_uv_lock()` runs `uv lock`
  when a sibling lockfile exists, and warns rather than fails when uv is
  absent, unexecutable, or slow: it runs *after* `bump_version` has committed
  pyproject.toml, so raising there would abort a ship on a half-applied bump —
  precisely the dirty tree this fixes. Bounded by a 120s timeout.

- **`fraisier deployment-status` no longer tracebacks on an unreadable
  `/run/fraisier`** (#326). `Path.exists()` propagates `EACCES`, and the
  directory is readable only by the deploy user — so the traceback hit exactly
  the operators most likely to run the command, following the hint
  `trigger-deploy` prints on timeout. Now a message naming the cause and the
  fix, exit 1. The same unguarded `exists()` in `_diagnose_deployment_status`
  is fixed with it.

- **`get_install_mapping()` no longer disagrees with the installer.** It mapped
  `systemd/poll-deploy.service` — a path the renderer never writes, under a
  name nothing installs — mapped restore-staging units nothing installs, and
  walked *every* fraise rather than this host's, so on a multi-host box
  `scaffold-diff` compared units the box does not install and reported them
  missing. Now derived from the manifest.

- **`fraisier setup` on an unrecognised machine no longer provisions every
  environment** (#331). `_resolve_allowed_environments` matched the machine's
  hostname against *logical server names* only, never against
  `servers:.machine_hostnames` — the map that exists precisely because a
  logical server is not a machine hostname. A config shaped like

  ```yaml
  servers:
    acme-io:
      machine_hostnames: [pio]
  environments:
    production: {server: acme-io}
  ```

  matched nothing on `pio`, and no match returned `None`, which the caller
  reads as *provision everything*. Resolution now routes through
  `resolve_local_server` — the sole host authority since v0.56.0 — which
  consults `machine_hostnames` first.

  **Breaking for multi-host configs:** an unresolvable host is now an error,
  not a warning-then-widen. `setup` creates users, chowns application trees and
  installs and **enables** systemd units and nginx vhosts; doing that for every
  environment from a box that cannot identify itself is a refusal to answer
  combined with maximum action, and a live candidate for how a production-only
  host acquires development units — the #325 failure shape one level up. There
  is no deprecation cycle because the warning already existed, already fired,
  and #331 exists *because nobody acted on it*.

  The error names this machine, lists the hosts the config knows with their
  registered machines and environments, and prints all three exits copy-paste
  ready: a `servers:` registration snippet, `--server <host>`, and a new
  `--all-environments` flag for "everything, deliberately".

  Unaffected: configs where **no** environment declares a `server:`. That is
  single-host, and provisions everything as before — a separate branch, not a
  fallback, because there "everything" and "this host's" are the same set.

  Also: `--server` naming a server no environment declares is now an error
  instead of silently widening to every environment.
- **Deploy-daemon units now carry the install-helper socket routing** (#324).
  The scaffolded webhook unit baked in
  `Environment=FRAISIER_INSTALL_SOCKET_<FRAISE>_<ENV>=…`; the deploy-daemon
  unit behind every `trigger-deploy` — and so behind every timer and CLI
  deploy — did not. With an `install.user` different from the deploy user,
  `deployers/mixins.py` looks for exactly that variable, does not find it,
  and falls back to `sudo -u`, which the unit's own `NoNewPrivileges=yes`
  denies outright:

  ```
  Install command failed (exit code 1): sudo -H -u acme_app …
    stderr: sudo: The "no new privileges" flag is set, which prevents sudo
            from running as root.
  ```

  The identical deploy through the webhook succeeded — same config, same
  render, two units running the same code, one wired. Reported from
  acme.dev.

  Fixed as a symmetry property rather than a patch: a test sweeps every
  rendered unit whose `ExecStart` performs a deploy **in process**, and
  asserts they all carry identical routing and are all `NoNewPrivileges`-
  hardened. A third deploy-capable unit cannot be added unwired. Units that
  only *ask* for a deploy (`poll-deploy` runs `trigger-deploy`, which writes
  to a socket and hands off) are correctly excluded — the install runs in the
  daemon on the other end.

  Applies on re-scaffold + re-install.

### Rollout

**Re-scaffold and re-install on every host** — that is what applies these
fixes. `fraisier scaffold && sudo fraisier scaffold-install --yes`.

Both halves are required and in that order. `install.sh` now bakes in the
hashes of the artifacts it installs and refuses a tree from a different
render, so an installer and a scaffold dir regenerated apart will stop rather
than install a mismatched pair. That refusal is the feature; the fix for it is
always to re-run `fraisier scaffold` so both are regenerated together.

Two things will look new on the first run:

- `fraisier setup` on a multi-host box that matches no declared host now
  **errors** instead of provisioning every environment (#331). The message
  names the machine, the hosts the config knows, and the three ways forward.
  Single-host configs — where no environment declares a `server:` — are
  unaffected.
- `install.sh` ends with a coverage report: units owned by
  `fraisier scheduled-install`, and artifacts that are rendered and installed
  by nothing. Both sections are informational. The second lists real gaps that
  predate this release; they are now tracked rather than silent.

## [0.56.0] - 2026-08-03

Closes #325. **The webhook unit installed on a machine was not the one
rendered for it.** Reported from production (acme.io, 2026-08-03): a
prod-only host running the unit built for the dev host, so
`ProtectSystem=strict` denied every write to the production bare repo and
`git fetch` aborted with exit 255.

### What broke

The per-server filter was never wrong. `_build_context(config, server)`
produced exactly the right path set. What was broken is that nothing
guaranteed the file carrying that set was the file that got installed.

The deploy path regenerates the tree with `fraisier scaffold --output-dir
<state_dir>` and **no `--server`**, which takes the auto-per-server branch and
writes only slugged `fraisier-{project}-webhook-{slug}.service` files. All
three installers — the generated `install.sh`, `ServerSetup._plan_webhook_service`
and `ScaffoldRenderer.get_install_mapping` — asked for the *unslugged*
`fraisier-{project}-webhook.service`, a name that render never produced.
`install.sh` guarded its copy with `if [ -f ]`, so the step was **silently
skipped**, or silently copied whatever unslugged file survived in the state
dir from an earlier, differently-filtered render — content frozen from
whichever server context last wrote it.

Two more routes reached the same failure, both fixed here:

- `_collect_unique_servers` read only the global `environments:` section while
  the installer's host gating read the per-fraise configs too. A config
  declaring `server:` only under `fraises.*` looked server-less to the
  renderer — one unit carrying **every** host's trees, the #62
  least-privilege leak by a second route.
- An environment declaring no `server:` in a multi-server config matched no
  logical server, so its `git_repo`/`app_path` were rendered into **no** unit
  at all.

### Why nothing caught it

Every operator-side check passes: the paths exist, are owned correctly and are
writable from a login shell. Only a write attempted from *inside* the unit's
sandbox reveals it, and nothing ever attempted one. `fraisier doctor`'s #317
check compared `ReadWritePaths=` against dump directories only.

### The new contract

> When any environment declares a `server:`, the scaffold tree contains
> **only** slugged `fraisier-{project}-webhook-{slug}.service` files, and the
> installer resolves the slug from the machine hostname. When no environment
> declares a `server:`, the tree contains the single unslugged file. There is
> no fallback from the first mode to the second.

The **destination** unit name is unchanged — only the source filename inside
the scaffold tree carries the host. No unit rename, no `systemctl
disable`/`enable` dance, no `[Install]` change. `install.sh` and the units
ship from the same render by the same version, so there is no version skew.

### Fixed

- **The webhook unit is addressed by host and selected at install time**
  (`scaffold/renderer.py`, `templates/core/install.sh.j2`, #325). `install.sh`
  bakes `_FRAISIER_MACHINE_WEBHOOK` alongside the `machine_env_map` it already
  had, and copies the unit matching `hostname -s`. The `if [ -f ]` guard is
  gone along with the comment asserting that "the bootstrap renderer is always
  called with `--server`" — the false premise the whole bug rested on.
- **One resolver for "which environments are local"** (`config/loader.py`).
  `FraisierConfig.iter_environment_servers()` is the single walk over both
  declaration sites; `declared_servers()`, `get_environments_for_server()` and
  therefore `get_machine_environment_map()` all derive from it.
- **`ServerSetup` no longer drops its server** (`setup.py`). It built
  `ScaffoldRenderer(config)` with no filter while `_resolve_allowed_environments`
  auto-detected the host for the plan, so the plan and the tree could disagree.
- **`get_install_mapping` and `_plan_webhook_service` resolve the same source
  as `install.sh`** via one shared `local_webhook_source`, so `scaffold-diff`
  stops reporting a phantom missing file.
- **Stale webhook units are swept from the tree** on an unfiltered render —
  both a slugged unit for a server dropped from the config and the legacy
  unslugged file. A `--server` render deliberately sweeps nothing: it holds
  one host's share of the truth.
- **A failed regeneration reports stderr** (`deployers/base.py`). It reported
  stdout only, which after this change would show the operator the successful
  part of a refused render and no reason.

### A render now refuses rather than narrowing

Three conditions abort the render instead of emitting a smaller unit. A
non-zero scaffold exit already becomes a `DeploymentError`, so a deploy that
cannot render a correct unit stops *before* the install step.

- `--server` naming a server no environment declares. This previously rendered
  a unit with the fraisier state directories and no application paths —
  installable, and then broken on every deploy.
- An environment that declares no `server:` while others do. Rejected rather
  than treated as hosted everywhere: "everywhere" re-creates the #62 leak by
  default and makes the permissive reading of a half-migrated config the
  safe-looking one. The error names the environment and the servers available.
- A rendered `ProtectSystem=strict` unit missing a `git_repo`/`app_path` of an
  environment its host runs. Checked against the rendered text, so it holds
  however the filtering was reached.

### Added

- **Deploy-start sandbox probe** (`deployers/api.py`). The deploy already runs
  inside the sandbox, so it creates and unlinks a file in each of this
  environment's `git_repo` and `app_path` before the first git operation — a
  real write, not `os.access`, which answers a different question. The
  reported failure surfaced as `git fetch` exit 255; it now surfaces as a
  diagnosis naming the path, the unit and the remedy.
- **`doctor` check `webhook_hosted_trees_writable`** — the #317 check's shape
  widened from dump directories to every hosted environment's trees. Reads the
  **installed** unit, so it catches the upgrade-without-re-scaffold case and
  hand-written units. A `warn`, matching #317: a hard failure would break hosts
  limping along on a hand-edited unit that works.
- **`fraisier doctor --probe-sandbox`** — opt-in active probe that spawns a
  transient `ProtectSystem=strict` unit over the *rendered* `ReadWritePaths=`
  and writes into each path, for checking a host before installing. Needs
  root; skipped cleanly without it.

### Conditional design decision

`_regenerate_scaffold` still renders **unfiltered**, deliberately: the tree is
host-independent and selection happens at install, so one tree stays valid for
every machine, which is what the state dir is for.

That is safe **only** under two invariants, and not otherwise. **(M)** mode is
a function of the config alone — `--server` narrows which slugs a render
emits, never the mode — so an unfiltered regen of a multi-server config emits
every slug and no host-agnostic unit. **(N)** the installer never falls back
to an unslugged leftover. Together, the all-paths unit that would re-create
the #62 leak is never written *and* never installed. **If (M) or (N) is ever
relaxed, `_regenerate_scaffold` must start passing `--server` in the same
commit.** `TestModeIsAFunctionOfTheConfigAlone` is the tripwire.

### Two deliberate test-contract changes

Both in `TestWebhookServerFiltering`, both carrying the rationale in their
docstrings so a later reader does not take the diff for a regression:

- `test_webhook_includes_only_local_server_paths` now reads the **slugged**
  file. It used to assert that a `--server` render writes the host-agnostic
  name with host-filtered content — that pairing is the bug. The filter it
  pins is unchanged and still correct; only the filename moved.
- `test_webhook_server_with_no_matching_environments` is replaced by
  `..._is_an_error`. The old assertion — that an unknown `--server` renders a
  pathless unit silently, with exit 0 — *was* the behaviour it pinned.

### Notes for operators

- **Re-scaffold and re-install on every machine**: `fraisier scaffold && sudo
  fraisier scaffold-install --yes`. Until you do, the installed unit is
  whatever is there now.
- **Add `server:` to every environment** if any environment has one. A render
  refuses otherwise, naming what to add.
- **A `prod-paths.conf` drop-in added as a workaround can be removed** after
  upgrading and re-scaffolding. Leaving it is harmless — a drop-in's
  `ReadWritePaths=` adds to the unit's list rather than replacing it.
- **`fraisier setup` on a machine registered under no logical server** skips
  the webhook install with a warning instead of copying a file that no render
  wrote. Pass `--server` there.
- Nothing changes for a genuinely single-server config: the tree still holds
  one unslugged unit.

## [0.55.0] - 2026-08-01

Closes #321. **Automatic rollback has never run in fraisier's own deployment
model.** Reported by a beta tester from journal evidence — every successful
webhook deploy logged `(None -> sha)` — and reproduced here.

### Fixed

- **`get_worktree_sha` now reads the SHA that is actually deployed** (`git/operations.py`, #321). It ran `git -C <worktree> rev-parse HEAD`, but the bare-repo + worktree layout leaves the worktree with **no `.git` directory** — which is exactly why `fetch_and_checkout` passes `--git-dir/--work-tree`. The call failed with `fatal: not a git repository`, was caught, and returned `None` on **every** deploy rather than only the first, as its docstring claimed.

### ⚠️ What that meant

`_previous_sha` is assigned from that function and nothing else. With it permanently `None`:

- **`_restore_previous_state` returned immediately** — no git revert, no service restart. A failed deploy left the worktree and venv **ahead of the database**.
- The database rollback never received a target.
- `rollback()` and the deploy-timeout rollback path were no-ops.
- `get_current_version()` had the same flaw, so deploy results always reported `old_version: null`.

Status reporting was *honest* throughout — with nothing restored, v0.51.0's classifier correctly reported `FAILED` rather than `ROLLED_BACK` — which is why this never surfaced as a wrong-status bug. The safety net accurately reported doing nothing.

### Notes for operators

- **Rollback now actually happens on a failed deploy.** If you have been relying on manual recovery, expect the deploy to revert the worktree and restart the service on the previous commit by itself.
- **`old_version` starts being populated** in deploy results, notifications and the status file, where it was previously always null.
- Nothing to re-scaffold: this is package code, not a generated unit.

### Known limitations

- **A genuinely first deploy still has no previous SHA**, so there is still nothing to roll back to — correctly reported as `FAILED`.
- **Fixed for the bare-repo + worktree model and the plain-clone fallback**; a layout that is neither still returns `None`.
- **This does not change what rollback *does*** — only that it now runs. The database half remains governed by the strategy, and a git-only revert still reports `ROLLED_BACK` per v0.51.0.

## [0.54.0] - 2026-08-01

Closes #317 and #318. #317 is the important one: **the v0.52.0 pre-migration
dump gate could never succeed on a standard install**, so every deploy with
pending migrations failed closed.

Absorbs v0.53.1, which was merged but never published.

### Fixed

- **The dump gate's `output_dir` is now writable from the webhook unit's sandbox** (`core/fraisier-webhook.service.j2`, #317). The generated unit runs `ProtectSystem=strict` with a `ReadWritePaths=` list covering only the fraisier state dirs and the app/git trees. `database.pre_migrate_dump.output_dir` was never propagated into it, so `pg_dump` failed with `Read-only file system` and the gate — correctly — aborted the deploy. On any strict install, which is every scaffold-generated unit, the feature was a guaranteed deploy blocker on first use. Hit in production on acme.io, 2026-08-01.
- **`fraisier bootstrap` now uploads `scaffold.template_dir`** (`bootstrap.py`, #318). `_upload_config` uploaded exactly one file, so a freshly bootstrapped host had a `fraises.yaml` whose relative `template_dir` pointed at a directory nothing had created — the same single-file omission #312 fixed on the deploy path, at provisioning time instead. It now uploads the tree alongside the config, replacing it wholesale so a template deleted upstream cannot survive and keep shadowing a built-in.

### Added

- **`doctor` check `pre_migrate_dump_writable`** (#317). Reads the **installed** webhook unit — not the freshly rendered one — and warns when it is `ProtectSystem=strict` but does not allow writes to a configured dump directory. That catches the upgrade-without-re-scaffold case, which is the likeliest way to still be broken after this fix. Advisory: `warn`, never `fail`.

### Notes for operators

- **Re-run `fraisier scaffold && sudo fraisier scaffold-install --yes`.** The fix is in a generated unit; upgrading the package alone changes nothing. `fraisier doctor` will tell you if you have not.
- **Nothing was silently wrong.** The gate did its job — migrations were not applied, the service was not restarted, the database was untouched. The failure mode was a blocked deploy, not a corrupted one.
- **The config key is `output_dir`**, not `dir`. The issue text says `dir`; the code has always read `output_dir` (`strategies/_core.py`).
- **`fraisier bootstrap` now uploads `scaffold.template_dir`** (#318) — see the note below, carried from the unpublished v0.53.1.
- **`--dry-run` names the template upload** in its plan, and an absolute `template_dir` is still never uploaded.

### Known limitations

- **Only the webhook unit's sandbox was widened.** If you run the deploy through a different unit, or carry a hand-written one, it needs the same `ReadWritePaths=` entry — the doctor check reads the generated unit's path, so a custom unit is not inspected.
- **The doctor check does not attempt a real write.** It compares the configured directory against the unit's allowlist textually; it will not catch a directory that is allowlisted but unwritable for some other reason (ownership, full filesystem, read-only mount).
- **The template-dir upload is best-effort** (#318): a failure is logged loudly but does not abort provisioning, so a host can still end up on built-in templates.
- **`fraisier setup` is unaffected** by #318 — it renders and installs locally and never populates `/opt/fraisier`.

## [0.53.0] - 2026-07-31

Closes #310, #311 and #312 — all three found by running fraisier in anger on
acme.dev, and all three of the same shape: **something silently did not
happen, and nothing said so.**

Two of them are the halves of one incident. On 2026-07-30 at 00:00 UTC the
staging-restore timer fired **on top of an in-flight deploy**, stopped the API
service and terminated every connection to the staging database. The deploy's
`pg_restore` died with `FATAL: terminating connection due to administrator
command`, the deploy reported FAILED, and staging was left half-restored. Two
independent defects had to line up for that: the timer fired at an hour nobody
had scheduled, and nothing stopped a restore running concurrently with a deploy.

### Fixed

- **`db restore` now holds the deployment lock** (`cli/db.py`, #310). `fraisier.locking` has always provided per-fraise mutual exclusion and the webhook wraps every deployment in `deployment_lock(fraise)` — but the `db restore` CLI never acquired it, so a timer-, cron- or hand-driven restore ran completely unsynchronised with deploys of the same fraise. It now takes the same lock, across the whole live restore.
- **The staging-restore timer no longer fires twice a day** (`core/restore-staging.timer.j2`, #311). The template carried both `OnCalendar=daily` and `OnCalendar=*-*-* 02:00:00` under a comment promising 2 AM. `OnCalendar=` **accumulates** — per `systemd.timer(5)` the trigger list resets only when the *empty* string is assigned — so the unit also fired at 00:00. Confirmed live: `systemctl list-timers` showed LAST 02:00 / NEXT 00:00 on the same unit, which a single-trigger timer cannot do.
- **`scaffold.template_dir` now reaches the server** (`deployers/base.py`, `scaffold/renderer.py`, `config_watcher.py`, #312). A project could override a built-in template, watch it render correctly with `fraisier scaffold`, and get the built-in on the deployed host with nothing said. Three causes stacked: a relative `template_dir` resolves against the *config* directory (`/opt/fraisier`) rather than the app checkout; config sync copied only `fraises.yaml`, so the template tree never left the repo; and `ConfigWatcher` hashed only `fraises.yaml`, so a template-only commit never triggered regeneration at all. Verified live, where the customised file was **`sudoers.j2`** — an operator believing a privilege rule was deployed when it was not.

### Added

- **`fraisier db restore --skip-if-locked`** — exit 0 with a clear line instead of failing when a deploy holds the lock. The generated `restore-staging.service` passes it: a concurrent staging deploy is itself restoring from production, so a collision means the work is already being done. Without this the new lock would convert a harmless overlap into a nightly failed unit.

### Changed

- **A missing `template_dir` is now a warning, not silence** (#312). `jinja2.ChoiceLoader` falls through to the built-ins when the configured directory is absent — no exception, no log line. Fraisier now warns and names the **resolved** path, since the relative resolution is the trap. Deliberately not fatal: deploys currently running on built-ins must not start failing on upgrade.
- **Change detection covers the template tree** (#312). Paths are hashed alongside contents and sorted, so the digest is order-independent and an edit, an addition or a **rename** all count as a change.

### Notes for operators

- **Re-run `fraisier scaffold && sudo fraisier scaffold-install --yes`, then deploy once.** #310 and #311 live in generated units; #312's template sync happens during deploy-time config sync. Until both, hosts keep the old behaviour.
- If you applied the `flock` drop-in from #310 as an interim mitigation, it can be removed — it is harmless if left.
- **`--dry-run` does not take the lock.** It mutates nothing, so a running deploy will not veto a plan preview.
- **A lock that cannot be evaluated is an error, not a skip.** If the lock directory is missing or unwritable, `db restore` fails with a message naming it — even under `--skip-if-locked`. "I cannot tell whether a deploy is running" must never be treated as "no deploy is running". `/run/fraisier` is tmpfs, created by the webhook unit's `RuntimeDirectory=`; `restore-staging.service` already depended on it for its systemctl socket, so this is not a new requirement.
- **The template sync replaces the directory wholesale.** A template deleted in your repo will not survive on the server — the point, since a stale override would otherwise shadow the built-in indefinitely. An **absolute** `template_dir` is never synced; that names a location you manage yourself. If you have been hand-placing templates under `/opt/fraisier/`, move your source of truth into the repo.

### Known limitations

- **Only `db restore` was given the lock.** The other `db` subcommands (`exec`, `reset`, `migrate`, `build`) still run unsynchronised. `restore` is the one that stops the service and terminates connections, so it is the one that destroyed a deploy — but the same class of collision is reachable through `db reset`, and closing that is a separate change with its own blast radius.
- **The lock is per-fraise and per-host.** Cross-host coordination still requires the `database` lock backend, unchanged here.
- **Nothing recreates `/run/fraisier` for a timer firing while the webhook is stopped.** The failure is now legible rather than a traceback, but it is still a failure.
- **Custom templates come from whichever fraise deployed last.** `template_dir` is project-level while `app_path` is per-fraise-per-environment, so in a multi-repo project the last deploy wins. That is exactly how `fraises.yaml` syncing already behaves; this inherits the wart rather than introducing it. Re-anchoring resolution at the app checkout was considered and rejected for the same reason.
- **The template sync is best-effort.** A failure is logged loudly but does not abort an otherwise-successful deploy, so a host can still end up on built-ins; the new render-time warning is what surfaces that.
- **Nothing validates that a custom template is still compatible.** Overriding a built-in that later gains a context variable fails at render time under `StrictUndefined` — on the server, mid-deploy.

## [0.52.0] - 2026-07-31

Adds an enforced pre-migration backup gate for production deploys, plus a
`doctor` check for a start-time regression that is easy to miss.

### Added

- **Verified pre-migration dump gate for the `migrate` strategy** (`database.pre_migrate_dump`). When enabled and migrations are pending, `MigrateStrategy` takes a `pg_dump` of the target database and verifies it (`pg_restore --list` TOC read + size-sanity against the previous dump, reusing the backup runner's truncation guards) **before** applying anything. A dump that cannot be produced or fails verification aborts the deploy with the schema untouched — *no fresh verified dump ⇒ no migration* — bounding production RPO to the moment immediately before the deploy instead of the last scheduled backup. Config: `enabled`, `output_dir` (required), `compression` (default `zstd:9`), `jobs`, `min_free_gb`, `retention_hours` (pruning runs only after a successful dump). No-op deploys (nothing pending) skip the dump. Note: the pre-existing `backup_before_deploy` key only ever affected the dry-run display; this gate is the enforced replacement.
- **`doctor` warns when a `uv sync` install command omits `--compile-bytecode`** (#298, #307). Since v0.50.1 the app unit runs with `PYTHONDONTWRITEBYTECODE=1`, so an install that lays down no bytecode cache pays it back at every start — measured at ~434 ms on a 49 MB site-packages app. The two settings compose (the env var disables bytecode *writing*, not reading), so an install-time cache is still used at runtime, and those install-user-owned caches are excluded from the v0.51.0 `__pycache__` sweep. `doctor` now points this out instead of leaving it to be discovered as a slow start.

### Internal

- Type-check floor driven to zero and CI made to hold it there (#309); pre-commit aligned on ruff 0.16.0 across every hook that gates the repo (#308); install-helper crash-logging test no longer depends on how the suite is invoked (#306).

## [0.51.0] - 2026-07-29

Four fixes that had been carried as separate branches, released together.
Closes #284, #294, #296, #303. **Read the compatibility note first** — #296
changes the status reported by nearly every failed deployment.

### ⚠️ Compatibility — deployment status

A failed deploy that reverted the working tree and restarted the service now reports **`rolled_back`** where it previously reported **`failed`** (#296). Most deploy failures on a box with history fall into this case: the automatic restore git-reverts on *every* failure that has a previous SHA, migrations or not.

- **Alerting that tests `state == "failed"` will stop seeing most failed deploys.** Test membership in `status.FAILURE_STATES` (`{failed, rolled_back, rollback_failed}`) instead — that set exists for exactly this reason and has since v0.49.0.
- **Deployment-history stats shift too.** A `rolled_back` result is mapped onto `mark_deployment_rolled_back`, so `fraisier ops` shows these under "Rolled back" rather than "Failed". The deploy is still recorded as unsuccessful.
- Nothing inside fraisier needed changing: `cli/_info.py`, `cli/ops.py`, `notifications/base.py` and the webhook already handle `rolled_back`.

### Fixed

- **The generated sudoers rule now authorises the command the deploy actually runs** (`core/sudoers.j2`, #294). Every rule was rendered as `NOPASSWD: <cmd> *`, but the deploy invokes `sudo -H -u <install_user> <install.command>` and appends nothing. sudo requires a trailing ` *` to match **at least one** further argument, so the rule never matched: the `sudo -u` install fallback has never been authorised for any project, and would have prompted for a password and failed non-interactively. Settled against sudo's own policy engine (1.9.17p2) with `sudo -l`, which checks the policy without executing — the real invocation reported NO MATCH while a control with a trailing argument matched. The wildcard is gone.
- **`fraisier setup` now populates `scaffold.state_dir`** (`setup.py`, #284). After a bare `setup`, `{state_dir}/install.sh` did not exist. That exact path is baked into the scaffold-install-helper unit as its `ExecStart` argument, and the helper daemon exits 1 at startup when it is missing — so the socket never came up and every deploy silently fell back to the slower subprocess install path, until the first config-changing deploy regenerated the tree. Same silent-degradation class #283 closed for `bootstrap`, narrowed to the manual-`setup`-without-a-deploy window.
- **Stale `__pycache__` sweeps now match any foreign owner, not just root** (`core/install.sh.j2`, #303). v0.48.0 widened the owner filter for the *new* uv-tool sweep only; the app-venv and `~/.local/lib` sweeps kept `-user root`. Residue written by `service.user` — an identity independent of both `deploy_user` and `install.user`, i.e. exactly the #292 failure class — therefore survived every sweep. The app-venv sweep now targets the identity that actually owns that venv (`install.user`, falling back to `deploy_user`).
- **The `__pycache__` remediation advice no longer hands you a command that cannot work** (`deployers/mixins.py`, `install_helper.py`, #303). Both `Permission denied` advice strings hardcoded `find … -user root`. The writer can be `service.user` (#292) or `install.user` (#286) — neither is root — so an operator hitting this exact error was told to run something that would match nothing. Both now resolve the venv's owner at paste time with `stat -c %U`.

### Changed

- **A git-only revert reports `ROLLED_BACK`** (`deployers/api.py`, #296). It is what actually happened: the tree is back on the previous commit and the service is running it. Reporting `FAILED` left an operator unable to tell that from an undefined half-deployed state — the same ambiguity #293 closed on the database axis, on the axis #293 deliberately left open. The status message names what was restored and does not mention the database when no migrations ran.
- `fraisier setup --dry-run` lists two new actions under a `scaffold` category: the copy into `state_dir` and the recursive chown of the result. No existing action changed.
- `/var/lib/fraisier/<project>/scaffold` is now created and owned by `deploy_user` by `setup`, matching what `bootstrap` already did.

### Docs

- **The two provisioning flows differ on purpose, and that is now written down** (`docs/deployment-guide.md`, `docs/cli-reference.md`, #284). A table contrasting `output_dir` (what you render and review) with `state_dir` (what the machine reads at deploy time), why `setup` writes both while `bootstrap` writes only the second, and a pointer from `setup` to `bootstrap` for fresh servers.

### Corrected

- **v0.50.1's release notes claimed existing `__pycache__` residue was already cleared by the sweep.** It was not, for the residue that entry is about. The v0.50.1 entry below now carries a correction pointing here. On v0.50.1 that residue must be cleared by hand:
  ```sh
  sudo find <app_path>/.venv -name __pycache__ ! -user "$(stat -c %U <app_path>/.venv)" -type d -exec rm -rf {} +
  ```

### Notes for operators

- **Re-run `fraisier scaffold && sudo fraisier scaffold-install --yes`** on every host. This release changes three generated artifacts — the sudoers fragment, `install.sh`'s sweeps, and (via `setup`) the scaffold state tree. Until you do, the installed copies keep the old behaviour.
- **The sudoers change is a tightening.** The rule now authorises exactly the configured `install.command` and nothing else. If you ran `sudo -u <user> uv sync --frozen --offline` by hand and relied on the fragment, that stops working — deliberately. Nothing automated did.
- **`fraisier setup` still installs from `output_dir`.** The render → `git diff` → install loop that makes it the manual flow is unchanged; `state_dir` is added as what the machine consumes, not substituted as what you install from.
- **The webhook env file is deliberately excluded from the `state_dir` copy.** It carries `FRAISIER_WEBHOOK_SECRET`, its only install target is `/etc/fraisier/<project>.webhook.env` at mode `0640`, and `state_dir` is world-readable.
- **A revert that itself failed still reports `FAILED`, deliberately.** `ROLLBACK_FAILED` means "the schema may be half-migrated, do not restart the service"; that is false when no migrations ever ran.

### Known limitations

- **#294 was verified on sudo 1.9.17p2 only.** The behaviour relied on is documented shell-style wildcard semantics, not a version quirk, but the probe answered for one version. A second, permissive rule was deliberately **not** rendered: it would authorise arbitrary extra arguments under NOPASSWD, for a caller that does not exist.
- **`setup` still installs from `output_dir`, so the trees can diverge** (#284). Hand-edit something under `state_dir` and the next `setup` overwrites it. The copy is also unconditional, not a sync — files present in `state_dir` with no counterpart in `output_dir` survive it, and nothing prunes `state_dir`.
- **Only the automatic post-failure restore changed** (#296). The explicit `rollback()` entry point already reported `ROLLED_BACK` in `ETLDeployer` and `ScheduledDeployer`; the timeout path builds its own result and is untouched. `fraisier status` still cannot distinguish a database rollback from a git-only revert — both write `rolled_back`, and only the message differs.
- **The sweep clears residue; it does not stop every writer** (#303). A process invoked *outside* systemd (a manual `sudo -u <user> …` while debugging) is still unconstrained — the leading candidate for #286's residue, and why #286 closed without a code cause being found. The sweep also runs at `scaffold-install` time only.

## [0.50.1] - 2026-07-28

Closes #292. Found while re-auditing the unit templates for #286 — not a cause
of #286, whose residue is elsewhere.

### Fixed

- **The app unit no longer byte-compiles into its own venv** (`core/service.j2`, #292). It was the only Python-invoking unit template without `Environment=PYTHONDONTWRITEBYTECODE=1`; the other eight all set it. It is also the one unit whose `User=` can be a **third** identity — `service.user`, independent of both `scaffold.deploy_user` and `install.user` — so the running app wrote `__pycache__` under `app_path/.venv/` owned by an identity the install user cannot unlink on the next `uv sync --frozen`. That is the #196 failure class from a direction #196 did not cover.

### Notes for operators

- **This costs startup time, deliberately.** `--compile-bytecode` is used nowhere, so the venv has never been precompiled at install time; with bytecode writing off, every start recompiles site-packages *and* your app modules. On a `Restart=on-failure` unit that starts rarely this is the right trade against an un-cleanable venv, but it is a real cost on a large codebase.
- **It is overridable.** The directive is emitted *before* the `service.environment` loop, and systemd resolves a repeated `Environment=` assignment last-wins, so `service.environment: {PYTHONDONTWRITEBYTECODE: "0"}` restores the old behaviour if you measure the cost and decide against it.
- Re-run `fraisier scaffold` and reinstall the unit to pick this up; an already-running service keeps its current environment until restarted. Existing `__pycache__` residue is cleared by the stale-cache sweep at `scaffold-install` time, as it was in v0.48.0.
  - **Correction (v0.51.0, #303):** that last sentence was wrong. The app-venv sweep filtered `-user root` only, so `service.user`-owned residue — exactly what this entry is about — survived it. Fixed in v0.51.0; on v0.50.1 the residue must be cleared by hand.

### Known limitations

- **Redirecting the cache rather than disabling it is not implemented.** `PYTHONPYCACHEPREFIX` pointed at a `service.user`-writable directory would keep both the compile cache and the ownership guarantee, but needs a state directory, its creation and ownership in scaffold, a `ReadWritePaths` entry and an uninstall sweep. Tracked separately (#298) rather than bundled here.
- The guard added over the unit templates classifies fail-closed from `ExecStart`: a unit whose executable is a Jinja variable is assumed to be Python. Only a concretely shell `ExecStart` is exempt, and the exempt set is pinned by name, so a wrong exemption fails the suite rather than passing silently.

## [0.50.0] - 2026-07-28

Closes #290. v0.48.0 fixed the half where source *deletes* a file and named the
half it did not fix; this is that half — source *reverting* a previously
promoted change.

### Fixed

- **A source-side content revert is no longer silently undone by the pre-merge** (`cli/sync.py`, #290). When source reverts a file to exactly its merge-base content, git's 3-way merge sees `ours == base` and resolves it as *take theirs* — with a zero exit code and no conflict, so the tier loop never saw it and target's stale promoted copy won. Given a correct merge-base that resolution is right; under squash promotion the base is the ancient fork point that never advances, so `ours == base` no longer means "source never touched this" but "source added it and then reverted it". A new pre-pass restores source's version when target's copy is source-derived. This is the same stale-anchor root cause as the deletion half, reached through a different code path.
- The `--dry-run` plan describes the second pre-pass alongside the first.

### Notes for operators

- **Only the exact revert to base content was affected.** A revert to any *other* content produces a real conflict, which tier 3 has resolved since v0.48.0; and a revert in one hunk while target edits a different hunk auto-merges correctly with both changes surviving. If you worked around this by hand-deleting or hand-reverting files directly on the target branch, that is no longer needed.
- **Target-authored content is never overwritten.** When target's copy of a differing file is not source-derived, sync keeps target's version and prints a warning naming the path. Promotion silently clobbering a target-side hotfix is a worse failure than a missed revert, so the gate fails closed in that direction.

### Changed

- `_propagate_source_deletions` and the new `_propagate_source_reverts` share a `_diff_paths` helper. Both compute candidates target-side (`origin/<tgt>` vs `origin/<source>`) rather than from a merge-base, and both keep `--no-renames`, without which git's default rename detection reports a rename as `R` and hides every rename-shaped deletion.

### Known limitations

- Detection is anchored on what the merge did to the **index**, so it only applies to the pre-merge inside `fraisier sync`. A revert lost by a merge performed outside the tool is not recovered retroactively.
- `_target_blob_is_source_derived` stops after 200 commits of source history for one path and treats exhaustion as "target-authored", leaving the file alone and warning. A revert to a file with a very long history on source can therefore still need a manual decision.

## [0.49.0] - 2026-07-28

Completes the other half of #272. v0.48.0 made the automatic database rollback
*run* when a migration batch partially applies; this makes the deploy *report*
what it did, so an operator can tell a clean schema revert from a dirty one.

### Fixed

- **A deploy now reports the outcome of its automatic database rollback** (`deployers/api.py`, #293). `_restore_previous_state` returned `None` and its only caller unconditionally built `DeploymentStatus.FAILED`, so `ROLLBACK_FAILED` was reachable from exactly two sites — the health-check and timeout paths — and never from a migration failure. A deploy that rolled the schema back cleanly and one that left it half-migrated reported identically. It now returns a `RestoreOutcome` the caller honours: `ROLLED_BACK` when the DB rollback succeeded, `ROLLBACK_FAILED` when it did not.
- **The rollback incident message is no longer overwritten** (`deployers/api.py`, #293). `_rollback_database` writes the operative text — *"Rolled back N of M migrations; K still applied. Do NOT restart the service until resolved."* — to the status file, and the failure handler then clobbered it with the original deploy error. The status write is now ordered after the restore and carries the restore's own message when it produced one. The incident *file* was always correct; this is about where an operator looks first.
- **`fraisier status` no longer shows a rolled-back deploy as a green success** (`cli/_info.py`). `_compute_deployment_state` matched `deploying|pending|failed|idle|success` only, so the `rolled_back` state — written since well before this change, by both `_finalize_rollback` and the timeout path — fell through to version comparison and rendered as `deployed ✓` whenever the reverted tree happened to match the latest tag. `rolled_back` and the new `rollback_failed` are now rendered explicitly, the latter as `ROLLBACK FAILED — schema dirty`.
- **`GET /api/status/{fraise}/details` reports rollback failures instead of "No failure to report"** (`webhook.py`). The authenticated details endpoint gated its failure payload on `state != "failed"`, so it would have answered `{"message": "No failure to report"}` for the new `rollback_failed` state — on the endpoint whose entire purpose is surfacing failure detail, for the one state that means the schema may be half-migrated. It now tests membership in `status.FAILURE_STATES`. This also fixes the pre-existing case of `rolled_back`, which the endpoint has always reported as no-failure.

### Changed

- `DeploymentStatusFile.state` may now be `rollback_failed`, in addition to the `rolled_back` it could already hold. The docstring documented neither. **Branch on `status.FAILURE_STATES` rather than `state == "failed"`** — new in this release precisely because equality checks silently mis-report a dirty schema as healthy.

### Known limitations

- **A failed deploy that was only git-reverted still reports `FAILED`.** `_restore_previous_state` git-reverts and restarts the service on *every* deploy failure that has a previous SHA, not just migration failures. Promoting those to `ROLLED_BACK` would change the reported status of nearly every deployment failure and break anyone alerting on `FAILED`, so it is deliberately out of scope here. Whether it *should* change is tracked as #296, which records both sides of the argument; two tests in `tests/test_rollback_status_reporting.py` pin the current behaviour on purpose.
- `_migrations_applied` is set in `__init__` and never reset between deploys within a single deployer instance.
- A **first** deploy (no previous SHA) with a partial batch still leaves the schema dirty — `_restore_previous_state` early-returns without one. Unchanged from v0.48.0.

## [0.48.0] - 2026-07-28

Five reported issues, plus five adjacent faults found while tracing them. Three
are fresh-box provisioning defects (#287, #288, #286); the other two are silent
data-correctness bugs — a partially-applied migration batch left a production
schema dirty (#272), and `sync` resurrected deleted files on every run (#290).

### Fixed

- **A partially-applied migration batch is now rolled back** (`dbops/confiture.py`, `errors.py`, `deployers/api.py`, #272). Confiture commits each migration as it goes, so a batch that fails part-way leaves the earlier ones applied and tracked — and it reports that via `MigrateUpResult.migrations_applied` even on the failure path. `migrate_up` discarded the count when raising, and `_run_strategy` only recorded it after a *successful* return, so `_migrations_applied` stayed `0` and `_restore_previous_state` took the "nothing applied, skip DB rollback" branch. A deploy could end `FAILED` with migration N still applied, no `migrate down`, and no incident file. `MigrationError` now carries `steps_applied` — distinct from the pre-existing `step`, which is a 1-indexed position rather than a count — and the deployer reads it off the exception before re-raising. `steps_applied=None` means "unknown" and deliberately skips the DB rollback: rolling back a guessed number of migrations is worse than leaving the schema for an operator. **This widens beyond `MigrateStrategy`** — `migrate_up` is shared with `ConfitureMigrateStrategy` and `RestoreMigrateStrategy`, and `RestoreMigrateStrategy.rollback` performs a template reset / drop+create, which previously never fired on this path.
- **`sync` no longer resurrects files deleted on the source branch** (`cli/sync.py`, #290). fraisier squash-merges its own sync PRs, so `git merge-base origin/<source> origin/<tgt>` never advances past the original fork point — the promotion model keeps its own anchor stale by construction. Deletion detection was anchored on it, so a file created on source *after* that ancient base and later deleted there was invisible, while the target still carried a copy from an earlier squash-sync; it resurrected on every subsequent sync. Candidates now come from the target side (present on target, absent on source), gated on source's history actually containing the deletion and on target's blob being source-derived rather than target-authored. Two further faults surfaced while building real-repo fixtures: `git rm` needs `-f` (the pre-merge stages the file's *addition*, so a plain `git rm` refused and the deletion degraded to a warning — the feature could not remove a file even when it found one), and tier-3 conflict resolution used the same stale anchor, so it almost never fired and resolvable conflicts fell through to a hard abort.

- **Sudoers `NOPASSWD` rules now carry a fully-qualified command path** (`scaffold/renderer.py`, #287). `_resolve_command_path` was a lookup against a six-entry dict, so any other `install.command[0]` — `bash`, `sh`, `python3`, `make` — was written into the `Cmnd` position verbatim. sudoers requires an absolute path there, so `visudo` rejected the whole fragment and `scaffold-install` aborted: the systemd units, the per-fraise install-helper socket, nginx and the PostgreSQL config were all left uninstalled (the apt packages and the systemctl-helper unit install run earlier and did complete). Resolution is now `_COMMAND_PATH_MAP` → `shutil.which` → a fixed FHS search list, with the hardcoded map deliberately outranking `PATH` because `fraisier scaffold` often runs on a machine that is not the target server. A token that resolves nowhere raises at scaffold time, naming the fraise, the environment and the directories searched, instead of emitting a fragment we know the parser will reject. Note this is a regression against our own advice — `README.md` recommends `command: [bash, scripts/deploy-install.sh]` as the stable-entrypoint convention introduced in 0.46.
- **`install.sh` validates the sudoers fragment before installing it** (`scaffold/templates/core/install.sh.j2`). It previously ran `sudo install` and *then* `visudo -c -f` against the **installed** copy, so a bad fragment was left in `/etc/sudoers.d/` — which sudo treats as fatal — while printing "File was not installed." Validation now runs against the staged source, and nothing is written unless it passes.
- **Relocated install-tool cache dirs are pre-created with the right owner** (`manifest.py`, #288). The install-helper unit points `XDG_CACHE_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `UV_CACHE_DIR`, `CARGO_HOME` and `npm_config_cache` at paths under `app_path`, because `ProtectSystem=strict` makes that the only writable root. But `ReadWritePaths` lifts systemd's sandbox without changing ownership, and `app_path` is `deploy_user`-owned `0755` — so on a fresh box the install user could not create them and the first `uv sync` died with `Permission denied`. All seven paths (including `.local`, whose parent would otherwise be left root-owned by `_ensure_dir`, which chowns only the leaf) are now manifest-managed and created by `scaffold-install` owned by the install user. A drift test asserts every cache path the unit exports is manifest-registered.

- **Stale-`__pycache__` cleanup now reaches the uv tool directory, and runs privileged** (`scaffold/templates/core/install.sh.j2`). The existing sweeps could not have helped on three counts: they looked under `app_path/.venv` and `/home/$DEPLOY_USER/.local/lib` but **not** `~/.local/share/uv/tools/`, where uv actually installs tools; they matched `-user root` only, missing foreign-owned residue; and they ran `rm -rf` **unprivileged**, so the deploy user could not unlink another user's `.pyc` and the failure was swallowed by `2>/dev/null || true`. All three sweeps now run under `sudo` via `_run`, and a fourth covers the uv tool dir matching any owner other than the deploy user. Bounded to `-name "__pycache__" -type d` throughout. Side effect: because the sweeps now go through `_run`, `install.sh --dry-run` and `--validate-only` no longer delete anything — previously they did. This is **not** a fix for #286, whose stated cause (a missing `PYTHONDONTWRITEBYTECODE=1` on the install-helper unit) does not reproduce — that unit has set it since v0.6.0. It makes the reported symptom self-heal at the next `scaffold-install` whatever the true cause turns out to be.

### Changed

- **Ownership reconciliation no longer deletes non-regenerable paths** (`deployers/preflight_ownership.py`). A wrong-owner manifest path was `shutil.rmtree`d so it could "be recreated" — but that premise holds only for the venv. The check runs inside `_install_dependencies`, i.e. *after* the git checkout, so a wrong-owner `app_path` deleted the freshly checked-out tree and then ran the install command in a directory that no longer existed; nothing in the deploy path recreates it. Deletion is now opt-in via `ManagedPath.reconcile_ownership`, set on the venv alone; every other path raises `DeploymentError` naming the path, the actual owner, the expected owner and the `chown` that fixes it. This affects the sudo-fallback path only (first bootstrap) — the socket path never ran this check.

### Known limitations

- A deploy whose migration batch partially applies now **rolls the schema back**, but still reports `FAILED` rather than `ROLLBACK_FAILED`, and `_write_status` overwrites the rollback message in the status file. The incident *file* is written correctly. Tracked in #293.
- A **first** deploy (no previous SHA) with a partial batch still leaves the schema dirty — `_restore_previous_state` early-returns without one.
- #290's **content-revert** half is not fixed: when source reverts a change it previously promoted, the squash topology hides that from the 3-way merge in the same way. Different mechanism, separate fix; #290 stays open.

### Note for operators

- After upgrading, `fraisier validate-remote` will report **NOT READY** on existing boxes until `scaffold-install` is re-run, because the seven relocated cache dirs are new `create_if_missing` manifest entries. Re-running `scaffold-install` creates them and clears the report.
- `_ensure_dir` chowns only the leaf directory. On a box where a relocated cache dir already exists with wrong-owned *contents* (e.g. created root-owned by an earlier run), run `chown -R <install_user> <app_path>/.cache <app_path>/.local <app_path>/.cargo <app_path>/.npm` once.

## [0.47.1] - 2026-07-25

### Fixed

- **`install.sh` no longer restarts the scaffold-install-helper's own socket when it is being run *by* that helper** (`scaffold/templates/core/install.sh.j2`, `scaffold_install_helper.py`). Follow-up to #283: now that the socket daemon is valid at startup, a config-changing deploy under `NoNewPrivileges` finally *reaches* the socket install — and hit a self-inflicted race. The helper serves a request by running the baked `install.sh` as root, and that `install.sh` unconditionally ran `systemctl restart …scaffold-install-helper.socket`, which SIGTERMs the very helper process serving the request. The client then read an empty reply (`json.loads("")` → `Expecting value: line 1 column 1`), and because the webhook runs `NoNewPrivileges=true` it could not fall back to the neutered subprocess — so every config-changing deploy aborted *before* the DB step with a misleading "install-helper allowlist could not be re-baked" error, and no re-trigger or manual re-bake could clear it. The helper now exports `FRAISIER_VIA_SCAFFOLD_INSTALL_HELPER=1` when invoking `install.sh`, and `install.sh` skips restarting its own socket under that marker (the freshly-copied unit is `daemon-reload`ed and takes effect on the next non-helper `scaffold-install` / post-upgrade restart). Manual and subprocess-fallback runs are unchanged.

## [0.47.0] - 2026-07-23

Follow-up to the 0.46 install-path work: the #279 re-bake was correct but never
reached the unit, because deploy-time scaffold regeneration rendered into the
wrong tree.

### Added

- **`scaffold.state_dir` — a single, project-level server-side scaffold tree** (default `/var/lib/fraisier/{project}/scaffold`), the source of truth every deploy-path consumer resolves against (#283). See the Fixed entry below.

### Fixed

- **Deploy-time scaffold regeneration now renders into the app tree the install step reads from** (`deployers/base.py`, #282). `scaffold.output_dir` is relative (`scripts/generated`), so it resolves against the render process's CWD — and `_regenerate_scaffold` / the `_install_scaffold` subprocess fallback ran with `cwd = config_path.parent`, i.e. the fraisier daemon's config dir (`/opt/fraisier`). But the scaffold-install-helper socket runs a baked `install.sh` that self-locates under the project's app tree (`app_path`, `= /opt/{project}`) and copies the generated units into `/etc` from there. On any box where the project isn't literally named `fraisier`, regeneration wrote the fresh install-helper unit (with the new `--deploy-user` command) into `/opt/fraisier/scripts/generated/`, while the socket install re-installed the stale unit from `app_path/scripts/generated/` — so a changed `install.command` never reached the unit and every deploy failed at the install step with `command not allowed`, with no self-service recovery (the #279 re-bake was re-baking the wrong tree). Superseded within this release by the `state_dir` unification below (#283).
- **The server-side scaffold location is now a single, explicit, project-level `state_dir`** (`config/`, `scaffold/renderer.py`, `deployers/`, `bootstrap.py`, `cli/scaffold.py`, #283). Previously the "scaffold tree" was derived three inconsistent ways — a hardcoded `/opt/{project}` baked into the scaffold-install-helper's `ExecStart`, the per-env `app_path` used by regeneration/staleness, and the CWD-relative `output_dir` — which only agreed by the coincidence `app_path == /opt/{project}`. Since every `app_path` in the examples is under `/var/www/...`, that coincidence usually failed: the helper's baked `install.sh` path pointed at a tree bootstrap never populated, so the socket daemon exited at startup and every install *silently* fell back to the subprocess path (whose `sudo` is neutered under `NoNewPrivileges`). Now `scaffold.state_dir` (default `/var/lib/fraisier/{project}/scaffold`, already writable by every `ProtectSystem=strict` deploy unit and readable by the root install helper — so no `ReadWritePaths` changes and no upgrade ordering problem) is the one location that regeneration renders into (`scaffold --output-dir`), the socket helper bakes its `install.sh` path from, the subprocess fallback installs from (`scaffold-install --output-dir`), the staleness check compares against, and **bootstrap now persists the rendered tree into** (so the helper is valid immediately, not only after the first config-changing deploy). `app_path` no longer participates in locating scaffold units; `scaffold.output_dir` reverts to a purely local render/review concern. A scaffold-install-helper socket that is present but unreachable (crashed daemon) now logs a **WARNING** instead of silently degrading. Operators who prefer `/opt/{project}` can set `scaffold.state_dir` explicitly (that path additionally requires whitelisting it in the deploy units).

## [0.46.0] - 2026-07-22

Install-path hardening. Five defects on one deploy path, all surfaced by a
single incident: a `acme` `install.command` change (a `bash -c` wrapper)
that failed to deploy, gave no useful error, then "succeeded but did nothing"
once patched — and, when the socket path was investigated, turned out to be
blocked by a stale allowlist under a strict sandbox.

### Fixed

- **`sudo -u` install fallback now sets `HOME` via `-H`** (`deployers/mixins.py`). Without it, `sudo` kept the invoker's `HOME` (`/root` when the deploy runs as root) and HOME-writing tools (`uv`/`pip`/`cargo`/`npm`) failed with `Permission denied` writing their caches under `/root/.cache`. The install-helper socket path was already correct — it runs as the install user via systemd `User=`, so its `HOME` is right by construction — which is why the failure only showed on the sudo fallback (#276).
- **Install-failure errors now surface the captured `stderr`** in the `DeploymentError` message (bounded to the last 2000 chars), so the real cause lands in the deploy journal instead of only in the un-rendered context dict. A generic `.cache` + `Permission denied` heuristic points at the HOME fix above; the socket path gets the same surfacing with a reworded hint (it never uses sudo). Note: `stderr` now reaches `status.error_message` and the authenticated `/api/status/<fraise>/details` endpoint — a wider (token-gated, bounded) surface than before (#277).
- **A changed `install.command` is now re-baked into the running install-helper allowlist during the deploy** (#279). The install-helper enforces an exact-match allowlist baked into its systemd unit; when the command changed, the running helper still accepted only the *previous* command and rejected the deploy with `command not allowed`. `install.sh` used `enable --now` on the socket (a no-op on a running unit), so the stale-argv service kept running — now it stops the service and restarts the socket so the next install re-execs with the new allowlist. Those re-bake steps run via a new fatal `_run_strict` (not the failure-swallowing `_run`), and a failed post-pull scaffold re-bake now **aborts the deploy loudly**, naming the stale allowlist, instead of continuing into a masked `command not allowed`. The install-helper rejection message now names the expected vs received command. The allowlist boundary is kept (request-time config validation was explicitly rejected — it would validate against attacker-writable config).
- **Install caches relocated under `app_path` so the install step works under `ProtectSystem=strict` for any toolchain** (#280). The install-helper unit was hand-fitted for `uv` only (whitelisting `~/.cache/uv`); a wrapper running anything else hit the read-only sandbox. `XDG_CACHE_HOME`/`XDG_DATA_HOME`/`XDG_STATE_HOME`/`UV_CACHE_DIR`/`CARGO_HOME`/`npm_config_cache` are now redirected under `app_path` (already writable), covering uv's managed-Python store as well as pip/cargo/npm. Recommended convention: make `install.command` a stable entrypoint (`[bash, scripts/deploy-install.sh]`) so install content lives in a reviewed repo script and the allowlist effectively never changes.

### Changed

- **The running webhook now picks up a synced `fraises.yaml` without a restart** (#278). `get_config()` cheaply `stat()`s the resolved config path on each call and rebuilds the singleton only when the mtime moves, bounding config staleness to a single deploy instead of "forever, until `systemctl restart`". A failed reload (torn, removed, or invalid file) keeps the last-good config, stamps the offending mtime so it doesn't thrash, and logs a warning — a bad config sync can no longer take down the webhook. `SIGHUP` (wired in the webhook `lifespan`, guarded so it can never crash startup) forces an immediate reload, making `systemctl reload` a supported operation (`ExecReload=/bin/kill -HUP $MAINPID` added to the webhook unit template). Config sync (`deployers/base.py`) now writes atomically (copy to a pid-unique temp file in the destination directory, then rename) so a reader never observes a torn config.

## [0.45.0] - 2026-07-21

Unifies confiture's exit-code / error-code classification onto a single, confiture-owned source of truth shared by contract with the Rust adapter (`fraisier-core`), and corrects the pre-#146 misreadings that had drifted into the Python side.

### Changed

- **Confiture exit-code classification now derives from a confiture-owned table** (`dbops/confiture_contract.py`). Confiture is the single source of truth: it owns the `(exit_int → semantic class)` table (`confiture.core.error_codes.EXIT_CODE_SEMANTIC_CLASS`, emitted by `confiture --exit-codes-json`, new in confiture 0.38). fraisier reads that table live at runtime, with a vendored copy as a fallback for an older confiture. The nine classes are `ok`, `internal_error`, `precondition_failed`, `db_unreachable`, `schema_error`, `invalid_config`, `lock_contention`, `git_error`, `irreversible_rollback`, and the three confiture-facing call sites are thin projections of it rather than re-encoding the mapping ad hoc. `tests/test_confiture_contract.py` enumerates the matrix and asserts the vendored copy matches confiture's live table; the Rust adapter (`fraisier-core`) vendors and verifies the same `confiture --exit-codes-json` output. Replaces two independently hand-maintained copies that had drifted.
- **Confiture floor bumped to `fraiseql-confiture>=0.38,<0.39`** (was `>=0.35,<0.36`), to consume the machine-readable exit-code table above. The migrate/build/preflight surface fraisier depends on is unchanged across 0.35→0.38; 0.37's `migrate verify` exit-code change is a CLI-only break fraisier's Python paths do not touch. The full suite passes against 0.38.

### Fixed

- **`_classify_exit_code` no longer encodes the pre-#146 world.** It mapped exit `2` → `validation_error` and `3` → `migration_error`, both wrong under confiture's current contract (exit `2` is a *reachable-but-uninitialised database* — no migration ledger, `PRECON_1001`; exit `3` is a *database connection failure*). It now projects the canonical table: exit `2` → `precondition_failed`, `3` → `db_unreachable`, `5` → `invalid_config`, `6` → `lock_contention`. Latent today (the `fraiseql-confiture>=0.35,<0.36` bound and a `classify_error` stderr match usually shadow it), it would have mislabelled real failures the moment either changed.
- **`confiture_status` detects an uninitialised database by error code, not the bare exit integer.** It read `returncode == 2` directly; it now branches on the canonical `precondition_failed` class (which keys on `PRECON_1001` in confiture's `--format json` error envelope), so the "tracking table absent" signal is recognised by confiture's own code rather than by an integer that only *happens* to coincide.
- **The preflight fatal-exit path no longer mislabels exit `2` as "validation".** The guard's comment claimed exit `2` was a validation error; it is the no-ledger precondition. The comment is corrected to confiture's real meanings, and `_format_preflight_failure` now names the failure by its canonical class (e.g. "database unreachable", "no migration ledger") instead of a bare `exit N`.

## [0.44.0] - 2026-07-16

Closes the standalone-restore tail of the ACL-stripping bug first fixed for the deploy path in a downstream deployment: `fraisier db restore` now re-applies the configured grant scripts, so a database refreshed outside a full deploy is no longer left grantless.

### Fixed

- **`fraisier db restore <fraise> <env>` now re-applies the configured `database.post_migrate` grant scripts after a successful restore** ([#273](https://github.com/fraiseql/fraisier/issues/273)). The `restore_migrate` strategy restores with `pg_restore --no-owner --no-acl` and, by design, applies no grants — re-applying `database.post_migrate` was the deployer's responsibility (`_run_post_migrate`). The webhook deploy path ran it; the standalone `db restore` CLI called `strategy.execute(...)` and returned on success **without** it. Any environment refreshed via the CLI — e.g. a nightly "restore staging from production backup" timer — therefore came back with every non-`public` schema stripped of `USAGE`, and any application/ETL/reporting role that isn't the schema owner could no longer connect. Real incident: a staging DB refreshed nightly by `restore-staging-from-production-backup.timer` wiped `acme_etl`'s grants every night at 00:00 UTC, yielding ~615 failed ETL runs over 7 days (`permission denied for schema tenant`) — each restore re-wiping the grants a human had manually replayed. `db_restore` now runs the post_migrate hooks after a successful restore and exits non-zero if a `halt` step fails.

### Changed

- **`post_migrate` load-and-run is now a single shared seam.** `deployers/api.py::_run_post_migrate` and the `db restore` CLI both delegate to `post_migrate.run_configured_post_migrate(database_config, *, app_path, runner)`, which resolves `database_url`, loads the configured steps, and runs them — a no-op when there is no `database_url` or no configured steps, and a `halt` step still raises `DeploymentError`. This keeps the deploy and CLI paths from drifting rather than duplicating the load-and-run logic in two places.

## [0.43.0] - 2026-07-07

Continues the confiture 0.33 migration shipped in 0.41.0: adopts fraiseql-confiture 0.35 and — the substantive change — moves the staging restore off a bare `pg_restore` onto confiture's three-phase `DatabaseRestorer`, so the matview-refresh fix (confiture #172) actually reaches fraisier's `restore_migrate` strategy.

### Changed

- **Confiture integration bumped to fraiseql-confiture 0.35.x** (pinned `>=0.35.0,<0.36`, was `>=0.33.0,<0.34`). The migrate/build/preflight surface fraisier targets is unchanged across 0.33→0.35 (`Migrator.from_config` → `MigratorSession.up/down/status/preflight`; the preflight `--against` `{ok, summary, issues[]}` JSON + exit `0`/`7` contract); 0.34 additionally defaults `Environment.name`/`include_dirs` so a migrate-only config validates directly, and 0.35 carries the restore matview fix adopted below. The upper bound still prevents silent drift onto a future schema change ([#262](https://github.com/fraiseql/fraisier/issues/262)).
- **Staging restore now runs through confiture's three-phase `DatabaseRestorer` instead of a single `pg_restore`** ([#270](https://github.com/fraiseql/fraisier/issues/270)). `dbops/restore.restore_backup` previously shelled out to `pg_restore -d <db> --no-owner --no-acl [-j N] <dump>` directly — so confiture's restorer, and its matview fix, never touched fraisier's restore path. A backup carrying a stats-sensitive materialized view then refreshed it **inside the parallel data phase on the empty `pg_statistic` of a freshly loaded database**, replanning into a catastrophic nested loop (25 min – 2h+) that hung the deploy and left staging unusable (a downstream incident: 2h+ on `REFRESH MATERIALIZED VIEW mv_maintenance_price` under `--jobs 4`). `restore_backup` now delegates to `confiture.core.restorer.DatabaseRestorer`, which holds every matview `REFRESH` out of the restore phases, runs a database-wide `ANALYZE`, then refreshes on real statistics (confiture #172). It maps the caller's `connection_url` to confiture's discrete `-h/-p/-U` (netloc **or** socket `?host=` form) with any password threaded through as `PGPASSWORD`, keeps the post-restore `REASSIGN OWNED` ownership fix and the identifier/path validation, sets `parallel_restore` for `jobs > 1`, and leaves confiture's own min-tables check off (the strategy validates the table count itself after `migrate up`). A confiture `RestoreError` (e.g. an unsupported plain-SQL dump) is returned as a failed `RestoreResult` rather than raised, so the strategy's `.success` branch is unchanged.

### Added

- **The restore phase breakdown now surfaces confiture's deferred-matview accounting.** `RestoreResult` carries `matviews_deferred` / `matviews_refreshed` / `analyze_ran` (`None`/`False` when the backup had no matviews), and `RestoreMigrateStrategy` logs them after the restore step so a deploy log shows when a refresh was held past `ANALYZE` ([#270](https://github.com/fraiseql/fraisier/issues/270), ask #3).
- **Real-PostgreSQL end-to-end regression for the deferred refresh.** `tests/integration/test_restore_matview_deferral.py` dumps a database carrying a populated matview, restores it through `restore_backup`, and asserts the matview comes out **populated** (not left `WITH NO DATA`) for both the serial (`jobs=1`) and parallel (`jobs=4`, the incident condition) paths — proving confiture and fraisier run together, not just that fraisier passes the right options. Existing restore unit tests were migrated onto the `DatabaseRestorer` seam.

## [0.42.0] - 2026-07-06

### Fixed

- **`fraisier sync` no longer aborts with the generic "HEAD is not a merge commit … this is a fraisier bug" message for states that are operator-fixable or outright safe** ([#268](https://github.com/fraiseql/fraisier/issues/268)). Two distinct triggers produced that abort, both with git's actual diagnostics swallowed by `capture_output`:
  - **`git merge` exiting non-zero without starting a merge** (e.g. `error: The following untracked working tree files would be overwritten by merge`). Sync treated every non-zero merge exit as "conflicts to resolve", found no unmerged paths, silently skipped the commit (nothing staged, no `MERGE_HEAD`), and tripped the pre-push guard with a single-parent HEAD — while the operator never saw git's stderr explaining the real problem. This failure class is now detected (non-zero exit + no unmerged paths + no `MERGE_HEAD`) and aborts immediately, printing git's own output verbatim plus remediation hints.
  - **A target strictly behind the source.** The pre-merge answers "Already up to date": no merge commit exists or is needed, and the push is safe (`origin/<target>` is already an ancestor of the sync head) — but the guard's `parents >= 2` assertion rejected it with the same misleading message.

### Changed

- **The pre-push guard now asserts the actual push-safety invariant** — `origin/<target>` must be an ancestor of HEAD and `MERGE_HEAD` must be cleared (the exact condition under which GitHub will not mark the sync PR `CONFLICTING`) — instead of requiring a two-parent HEAD. Its abort output now includes a HEAD summary, parent SHAs, and a `git status --porcelain` snapshot, so "please file an issue with the output above" ships with usable output.
- **`fraisier sync` now requires a clean working tree** and aborts pre-flight with the offending file list otherwise. `git checkout -B` carries uncommitted modifications onto the sync branch (where the pre-merge commit would silently sweep them into the sync PR), and untracked files can abort the merge mid-flow (#268's first trigger). fraisier never cleans, stashes, or deletes operator files itself; `--yes` does not bypass the guard. `--check` and `--dry-run` are unaffected.
- New end-to-end regression tests drive `fraisier sync` against real git repositories (bare origin + work clone, only `gh` stubbed), covering the reported conflicts-only-in-auto-resolved-files promotion, the strictly-behind target, and the dirty-worktree abort.

## [0.41.0] - 2026-06-30

Combines the confiture 0.33 migration and restore-preflight guard (developed as 0.40.0, never published) with the bounded worktree self-heal feature. The #262 *root-cause* fix (schema-qualified `--table` in `restore_tracking_data`) shipped in 0.39.1 and is included here.

### Added

- **Bounded worktree self-heal on a stale checkout (heal-once-then-escalate).** A `git checkout` that exits 0 but leaves the working tree stale would advance the deployed version over old code; v0.39.0 verified the worktree and failed hard on a mismatch. `fetch_and_checkout` now attempts a bounded recovery — force-repopulate the worktree from the tree (`read-tree --reset -u` + `update-ref --no-deref HEAD`) and re-verify — before giving up. The recovery is **bounded to avoid the silent-masking trap** ([#257](https://github.com/fraiseql/fraisier/issues/257)): if the *same* worktree mismatches again within N deploys of its last heal, the deploy fails hard and alerts instead of self-healing on every deploy, surfacing a recurring environmental cause (read-only FS, bad perms, flapping mount). Per-worktree deploy/heal state persists in the bare repo; only tracked files are touched (untracked `version.json`, virtualenvs, build output preserved). New guards in `tests/test_git_operations.py`.

### Changed

- **Confiture integration migrated to fraiseql-confiture 0.33.x** (pinned `>=0.33.0,<0.34`). The previous loose pin (`>=0.9.4,<1.0`) let environments resolve a newer confiture whose preflight `--against` JSON schema (`{ok, summary, issues[]}`) and exit codes (0/7) fraisier could not parse — the proximate surface of [#262](https://github.com/fraiseql/fraisier/issues/262). The integration (result shapes, preflight parsing, exit-code handling) now targets 0.33.x, and the upper bound prevents silent drift onto a future schema change.

### Fixed

- **Restore preflight no longer replays the entire migration history against a populated schema with an empty ledger** ([#262](https://github.com/fraiseql/fraisier/issues/262)). A schema-only restore recreates `tb_confiture` without its rows; a data-only load of zero rows leaves the preflight DB with the full schema but an empty applied-migration ledger, so confiture treats the whole history as pending and replays every already-applied migration — a cascade of false `already exists` / dependency failures (exit 7). The preflight now branches on the `tb_confiture` **row count** (not table existence), and `count_user_relations` distinguishes a *populated schema with an empty ledger* (a failed tracking-data restore) from a *genuinely fresh* backup, refusing to replay-everything against the former rather than emitting a false-positive cascade. (The underlying cause — `restore_tracking_data` passing a schema-qualified name to `pg_restore --table=` so zero rows loaded — was fixed in 0.39.1 and is included here; this guard is the belt-and-suspenders layer.)

## [0.39.1] - 2026-06-29

### Fixed

- **Restore-based migration preflight no longer replays the entire migration history against a populated schema** ([#262](https://github.com/fraiseql/fraisier/issues/262)). `PreflightDatabase.restore_tracking_data` makes the schema-only preflight DB *self-consistent* by loading the backup's migration-ledger rows, so the preflight replays only genuinely-pending migrations. It built that loader as `pg_restore --data-only --table={tracking_table}`, passing the configured tracking table **verbatim** — but the common configured value is schema-qualified (`public.tb_confiture`), and `pg_restore --table=` matches an *unqualified* relation name, so `public.tb_confiture` matched nothing and **silently loaded zero rows**. The ledger stayed empty, confiture saw nothing applied, and the preflight replayed the whole history (from the project baseline) against a DB that already had the full schema — failing en masse with `relation … already exists` / `cannot change name of view column …` and aborting the deploy on a false positive (exit 7) **before the real restore ever ran**, leaving the target DB untouched while the app version still advanced. (The 0.40.0 `count_user_relations` guard *detects* this populated-schema-but-empty-ledger state; this fixes the cause so the ledger actually loads.) `restore_tracking_data` now splits a schema-qualified value into `--schema=<schema> --table=<table>`. Verified empirically: `--table=public.tb_confiture` loads 0 rows; `--schema=public --table=tb_confiture` loads all. New regression guards in `tests/test_preflight_core.py` cover the qualified (split) and unqualified (passthrough, no `--schema`) cases.

## [0.39.0] - 2026-06-25

### Fixed

- **A deploy whose checkout leaves the worktree stale now aborts instead of recording the new version over old code.** `fetch_and_checkout` ran `git checkout -f <new_sha>` then `git reset --soft <new_sha>` against the bare repo and returned `(old_sha, new_sha)` with **no check that the worktree files actually became `new_sha`**. When that invariant broke — the incident behind this fix was a staging worktree frozen at an old commit for weeks while the recorded version advanced — every deploy ran preflight, migrations, and the restart against **stale code** while `version.json` and `/health` reported the new SHA as live, so a no-op deploy was indistinguishable from a real one. (Distinct from [#257](https://github.com/fraiseql/fraisier/issues/257), which stopped `version.json` being left *advanced ahead of the schema* on a failed migrate; here the **worktree itself** never advanced.) `fetch_and_checkout` now calls a new `verify_worktree_at_sha(bare_repo, worktree, sha)` immediately after the reset and **raises `DeploymentError` if the working tree does not match the deployed commit** — before the caller records the version. The guard diffs the working tree against `new_sha` with `git --git-dir/--work-tree diff --quiet <sha> --`, so it works whether or not the worktree carries a `.git` file and inspects only tracked files (untracked build artifacts and virtualenvs are ignored); on mismatch it lists the stale files, the expected SHA, and a `git … status` recovery hint. The check is deliberately **content-based, not HEAD-based**: the worktree's HEAD is read from the bare repo and `reset --soft` advances it even when the files do not, so a `get_worktree_sha(worktree) == new_sha` check would have passed straight through the exact reported symptom (frozen files, advanced version). It is also mechanism-agnostic — the originally suspected cause (a bare-repo `checkout -f` exiting 0 without populating the tree) did **not** reproduce in isolation (`checkout -f` populated correctly and `check=True` already catches a non-zero exit), so rather than guarding one hypothesised path the fix verifies the **end state** and catches any cause: frozen tree, partial checkout, or HEAD-advanced-but-files-stale. New regression guards in `tests/test_git_operations.py` cover the verification call wiring, the stale-worktree `DeploymentError` (with mocked and **real** bare-repo + worktree fixtures), and the healthy post-checkout pass.

## [0.38.0] - 2026-06-25

### Fixed

- **Migration preflight failures now show *why* — confiture's stdout diagnostics are surfaced instead of swallowed** (refs [#259](https://github.com/fraiseql/fraisier/issues/259)). When `confiture migrate preflight --against` exited with a fatal code (e.g. exit **7** = `PFLIGHT_REPLAY_FAILED`), `_run_confiture_preflight` raised `DatabaseError(f"confiture preflight failed (exit {code}): {result.stderr}")` — surfacing only **stderr**, which confiture leaves *empty* for these failures. confiture writes its structured failure report (the issue **code**, the **offending migration**, and the underlying **error/path**) to **stdout**, which fraisier discarded — so a restore-based deploy aborted with a bare `exit 7` and no cause, forcing operators to reproduce the failure by hand to learn what broke. `_run_confiture_preflight` now formats a diagnostic from confiture's stdout (`_extract_preflight_issues` / `_format_preflight_failure`): it lists each issue as `CODE message [migration N] — error`, falls back to raw stdout then stderr, and always appends the `--skip-preflight` escape hatch. Verified end-to-end against confiture **0.32.0**: a replay failure that reads a sibling repo file now reports `PFLIGHT_REPLAY_FAILED … Migration 0001 (recreate_widget) … [Errno 2] No such file or directory: '…/db/0_schema/funcs/widget.sql'`. This is the diagnostics layer of #259; it does not yet change *which* migrations source the replay sees (the suspected root cause), which the now-surfaced output will confirm.
- **Preflight no longer silently passes on an unrecognized confiture output schema** (refs [#259](https://github.com/fraiseql/fraisier/issues/259)). fraisier parses confiture's `--against` JSON as the 0.9.x shape (`{"against": {"migrations": [{success, error}]}}`). Newer confiture (0.30+, including the 0.32.0 some environments resolve under the `>=0.9.4,<1.0` floor) emits a different schema (`{"ok", "issues": [...]}`) with no per-migration `migrations` array — so `against_data.get("migrations", [])` returned `[]`, fraisier saw **zero** failures, and a soft (exit-1) preflight failure under a skewed confiture was silently treated as a pass. `_run_confiture_preflight` now raises a clear `DatabaseError` naming the version skew (and echoing the surfaced issues) when the output lacks the expected per-migration array, instead of swallowing it. JSON that fails to parse is likewise routed through the diagnostic formatter rather than raising a bare `JSONDecodeError`. New regression guards in `tests/test_preflight_run.py::TestRunConfiturePreflight` cover the fatal-exit stdout surfacing, the `--skip-preflight` hint, the stderr fallback, and the unrecognized-schema raise (they fail on 0.37.0 and earlier). **Follow-up (tracked, not in this release):** pinning `fraiseql-confiture` to a single tested version and aligning the parser to its `--against` schema, plus the migration-source root cause once the surfaced exit-7 output confirms it.

## [0.37.0] - 2026-06-25

### Fixed

- **A deploy that fails at the migration step no longer leaves `version.json` advanced — a failed deploy stops reporting the new version as live** ([#257](https://github.com/fraiseql/fraisier/issues/257)). In `APIDeployer.execute()`, `version.json` (what `/health` and `fraisier health` report) was written at Step 2.5, *before* the Step 3 database migration. `version.json` is a generated, git-ignored file, so when a migration (or its preflight) raised and aborted the deploy, neither the abort path nor the git rollback touched it: it was left **advanced ahead of the schema**. Because the deployed app reads `version.json` per request, `/health` then reported the **new** version while `tb_confiture` was unchanged and **no migration had applied** — and combined with a fire-and-forget webhook trigger (CI returns on webhook send, not on deploy result), a hard-failing deploy was indistinguishable from a successful one. The reported impact was a multi-day window where every deploy no-op'd migrations but reported the new version, caught only by manually inspecting `tb_confiture`. The naive fix — generate `version.json` *after* the migrate — is unsafe here: the **rebuild** strategy reads `version.json` *during* migration (`resolve_app_version` → stamps `app_version` into `tb_version`), so it must be fresh *before* migrations run; deferring it would make rebuild stamp the stale prior version into the database. Instead, `execute()` now **snapshots** `version.json` immediately before regenerating it (`_snapshot_version_json`) and **restores** it (`_restore_version_json`) on every aborted path — migrate / post-migrate / restart failure (the `except` handler), the health-check and smoke-test rollbacks (via `rollback()`), and deploy timeout. Restore rewrites the captured bytes, or removes the file when none existed before (first-deploy case), so a failed migrate leaves the **old** version reported — correctly signalling the deploy did not complete. The restore is gated on this run having snapshotted, so a standalone `fraisier rollback` never deletes a live `version.json`; and the health-check-rollback leak (which left `version.json` ahead under the same mechanism) is closed as a side effect. A smoke-test **halt** (no rollback) deliberately keeps the new `version.json`, since the new code is actually live and serving. New regression guards in `tests/test_deployers.py::TestVersionJsonAbortRollback` cover migrate-failure restore, the first-deploy removal, the successful-deploy keep, and the health-check rollback restore (they fail on 0.36.0 and earlier). Distinct from [#253](https://github.com/fraiseql/fraisier/issues/253)/[#255](https://github.com/fraiseql/fraisier/issues/255), which deferred the version bump in the `ship`/PR flow — this is the **deploy path's** `version.json` stamping.

## [0.36.0] - 2026-06-25

### Fixed

- **`fraisier ship` now shows *why* a check failed — the output tail, not the head** ([#255](https://github.com/fraiseql/fraisier/issues/255)). On a failed ship check, the pipeline printed only the **first 10 lines** of the captured output. Tools like pytest, ruff, and mypy print their verdict at the **end** (the failure summary, assertion diffs, the error list), so the ship log showed the startup banner / collection noise but not the actual cause — operators had to re-run the failing lane by hand to diagnose it (surfaced while fixing [#253](https://github.com/fraiseql/fraisier/issues/253)). `ShipPipeline._print_result` now prints the **last 30 lines** instead. When the output is longer than that window, it appends a `... N earlier line(s) hidden` note **and** writes the *full* captured output to a `0o600` log file under the XDG logs dir (`$XDG_DATA_HOME/fraisier/logs/ship-check-<name>-<stamp>.log`, shared with the existing `fraisier._output` tee layer), printing the path so nothing is lost. Output that fits the window is shown whole with no note and no log file (re-runs on a converged tree stay quiet). Log writes are best-effort — an `OSError` creating the directory or file degrades to "tail only" rather than masking the check failure. New regression guards in `tests/test_ship_pipeline.py::TestPrintFailureOutput` cover the tail-vs-head selection, the truncation note + full-log capture (including the `0o600` mode), and the short-output no-log path.

## [0.35.0] - 2026-06-25

### Fixed

- **`fraisier ship` no longer leaves a dirty, half-bumped working tree when a check fails** ([#253](https://github.com/fraiseql/fraisier/issues/253)). `ship <bump>` wrote the version bump to `pyproject.toml` (plus its byproducts — `uv.lock`, a regenerated `detect-secrets` baseline, etc.) *before* the validation/test phases ran. When a check then failed, the ship aborted correctly — nothing pushed, no PR — but the bump was already on disk: the operator had to `git restore` several files by hand before retrying, and a naive retry would bump *again* from the already-bumped number (`X → Y → Z` instead of `X → Y`). Because `ship` auto-commits uncommitted tracked changes, a later successful ship could also silently sweep the stray bump into its commit. The bump is now **transactional with respect to the check phase**: the next version is still computed up front, but the on-disk write is deferred behind an `apply_bump` callback that `_ship_with_pipeline` invokes **only after both the fix and verify phases pass**, immediately before staging and committing. A failed check therefore leaves the working tree exactly as the user left it — no stray bump to revert, no double-bump on retry. The two `git add --update` calls collapse into a single staging point after the bump (the check phases run against the working tree, not the index, so the pre-verify stage was redundant). The `ship --no-bump` path passes no callback and is unaffected. New regression guard `tests/test_ship.py::TestShipPipelineIntegration::test_ship_check_failure_leaves_version_unbumped` lets the fix phase pass, fails the verify phase, and asserts `pyproject.toml` is still at the original version (it fails on 0.34.0 and earlier).

## [0.34.0] - 2026-06-19

### Fixed

- **Migration preflight no longer false-positives when the backup is behind the live tracking state** ([#250](https://github.com/fraiseql/fraisier/issues/250) — the real root cause). After 0.33.0 shipped a diagnostic for the *non-transactional-skip* variant, the reporter confirmed their failing pair was fully transactional Python migrations — a **different, third mechanism**, now reproduced and fixed. `run_migration_preflight` restored the backup **schema-only** into the throwaway preflight DB (stripping the `tb_confiture` rows) and then asked confiture to resolve the *pending* set from the app's **live** config DB via `--config`. When the restored backup was several migrations behind that live DB (e.g. a multi-migration feature landed after the backup was taken), every migration the live DB already considered applied — but which was **absent from the older backup's schema** — was excluded from the pending set and never run. A later *pending* migration that depended on such an object (e.g. a `CREATE VIEW` over a table an earlier, already-"applied" migration creates) was then evaluated against a base that lacked it and failed with `relation "…" does not exist` — while `confiture migrate up` after a real restore applies the whole chain in order and succeeds. The tell was exactly what the reporter saw: **only the dependent migration appears in the failure list; the predecessor is absent** (because it was never pending). The pending source and the apply base were inconsistent. The preflight DB is now made **self-consistent**: after the schema-only restore, fraisier loads just the backup's tracking-table rows (`pg_restore --data-only --table=<tracking>`), then resolves the pending set from the preflight DB itself — so the set matches exactly what `migrate up` would apply after a real restore. Backups with no confiture tracking (a DB never managed by confiture) fall back to treating every migration as pending, preserving prior behaviour. The tracking-table name is read from the app's confiture config (`migration.tracking_table`, default `tb_confiture`); the synthesized preflight config is written `0o600` since it carries the throwaway DB URL. New regression guard `tests/test_preflight_e2e.py::TestPreflightBackupBehindTracking` reproduces the exact backup-behind-tracking scenario with real `pg_dump`/`pg_restore` and asserts it preflights green (it fails on 0.33.0 and earlier). The 0.33.0 non-transactional-skip diagnostic is retained and complementary — the two mechanisms are independent.

## [0.33.0] - 2026-06-19

### Added

- **Migration preflight now self-diagnoses the one genuine "inter-dependent pending" false alarm and names the escape hatch** ([#250](https://github.com/fraiseql/fraisier/issues/250)). The issue reported that `confiture migrate preflight --against` gives false positives for inter-dependent pending migrations on restore-based deploys — hypothesising that each pending migration is evaluated against the *pristine* restored schema inside its own rolled-back savepoint, so a later pending migration cannot see an object an earlier pending one creates. **That hypothesis is contradicted by the source and refuted empirically.** confiture's `MigratorSession.run_against()` applies pending migrations *cumulatively*: each migration runs in a per-version savepoint that is `RELEASE`d (kept, merged into the enclosing transaction) on success and only `ROLLBACK`ed at the very end via a single outer `preflight_run` envelope. A reproduction (`V0` backup → pending `V1 CREATE TABLE widgets` → pending `V2 CREATE VIEW … FROM widgets`) preflights **green** on confiture **0.9.4** (this repo's pinned floor), **0.18.0** (the version the issue reported), and **0.30.0** (latest) — at both the engine level and through the full fraisier chain (`extract_schema_only` → `PreflightDatabase` → confiture CLI subprocess). The reporter's symptom (*earlier passes, later fails with `relation … does not exist`*) is real but has a **different cause**: when an earlier pending migration is **non-transactional** (`CREATE INDEX CONCURRENTLY`, `ALTER TYPE … ADD VALUE`, or a Python migration with `transactional = False`), confiture *skips* it during preflight — it cannot run inside the SAVEPOINT the check uses, and fraisier never passes `--allow-non-transactional` — so any later pending migration that depends on the skipped one's object fails with `… does not exist`, blocking a deploy that would actually succeed in production. fraisier now detects this exact signature (a skipped non-transactional migration earlier in the run, plus a later missing-object failure) and, instead of a mysterious hard block, appends a diagnostic to `MigrationPreflightError` and surfaces the actionable escape hatch: *"N failing migration(s) reference objects created by earlier pending migration(s) that were skipped as non-transactional … re-run the restore with `--skip-preflight` to bypass the check."* The gate is **not** weakened for genuine failures — a missing-object error with no preceding skip is still a hard failure with the canonical "fix the migrations" hint, and `--skip-preflight` is surfaced on the `db preflight` failure footer as an emergency-only option. New on `MigrationPreflightResult`: `skipped_migrations`, `suspected_false_positive_failures`, and `false_positive_note` properties; `db preflight --format json` gains a `suspected_false_positive_count` field. Regression guards now lock the cumulative-success contract in both repos: confiture's `tests/integration/test_preflight_against.py::test_preflight_against_later_pending_sees_earlier_pending` (the missing counterpart to the existing failure-isolation test) and fraisier's `tests/test_preflight_e2e.py::TestPreflightE2EInterdependent` (full chain, real `pg_dump`/`pg_restore`). The `fraiseql-confiture>=0.9.4` floor is documented in `pyproject.toml` with the verified rationale.

## [0.32.0] - 2026-05-30

### Fixed

- **`fraisier sync` no longer aborts when a prior squash-merged PR left an orphan remote head branch behind** ([#248](https://github.com/fraiseql/fraisier/issues/248)). When a prior sync PR was squash-merged without `--delete-branch` (the GitHub Web UI default and the natural shape of `gh pr merge --auto --squash`), the remote head branch kept its pre-squash commits. The next sync run created a fresh local branch from `origin/<source>`, tried to push, and was rejected with `! [rejected] (fetch first)` — the whole sync aborted with `subprocess.CalledProcessError` and the operator had to `git push origin --delete <branch>` by hand and re-run. The push path now runs through a new `_push_sync_branch(...)` helper that pre-flights the orphan check (delete the remote branch when its most recent PR is MERGED or CLOSED, skip when OPEN) and retries once on the canonical non-fast-forward shape if the race window between pre-flight and push elected a PR merge in the gap. The retry uses plain push when the orphan can be reclaimed, and `--force-with-lease` only when a live OPEN PR is still using the branch — and only inside the new `fraisier/**` namespace. The push subprocess runs with `LC_ALL=C` so the English-only stderr sniffer (`"non-fast-forward"`, `"fetch first"`) is locale-stable regardless of operator environment. Reclaim deletes use `subprocess.run(..., check=False)` so a branch that vanishes between the exists-check and the `--delete` (concurrent fraisier run, manual cleanup) is treated as the desired end state rather than a fresh failure.

### Changed

- **BREAKING (operational, not API): sync branches moved into the `fraisier/**` namespace.** `fraisier sync` now creates `fraisier/sync/<target>-from-<source>` instead of `sync/<target>-from-<source>`. The new namespace is declared **fraisier-owned** in `README.md` — any branch under `fraisier/**` may be created, updated, deleted, or force-pushed by fraisier without warning. This contract is what makes the orphan-reclaim and the live-PR-race `--force-with-lease` retry above safe in principle, not just in practice. The previous flat `sync/*` namespace is no longer touched by 0.32; the rename has no fallback shim. **Upgrade note:** merge or close any in-flight pre-0.32 sync PRs **before** upgrading. After upgrade, a new sync run will not find the old PR via `_find_existing_pr` (it looks for the new branch name) and will open a fresh PR alongside the stale one — you will end up with two open PRs into the same target if the old one is still around. Old `sync/*` branches left in the remote are not auto-cleaned; delete them by hand (`git push origin --delete sync/<target>-from-<source>`) once their PRs are closed.

### Added

- **`fraisier/**` reserved as the tool-owned branch namespace.** Future fraisier commands will colocate their throwaway branches under this prefix (`fraisier/<command>/...`). Hand-authored work pushed under this prefix will be reclaimed on the next fraisier run — keep your branches outside it. See the new README "Branch namespace" section.

## [0.31.0] - 2026-05-30

### Fixed

- **Webhook self-upgrade no longer kills concurrent deploys** ([#246](https://github.com/fraiseql/fraisier/issues/246)). On multi-environment hosts (e.g. dev + staging served by one webhook), the canonical "merge fraisier bump → ship dev → ship staging" promotion previously hit a race: the second deploy arrived during the upgrade worker's restart window and was killed by systemd's `SIGTERM` mid-flight, with no retry. The upgrade worker now touches a `.draining` flag in `lock_dir` **before** running `uv tool install`, sleeps a short settle window so dispatch-accepted tasks reach their `with deployment_lock(...)` line, waits for any in-flight `*.lock` to be released (default 10-minute timeout), and only then issues the restart RPC. During that window the webhook returns `HTTP 503 Service Unavailable` with a `Retry-After: 60` header and a structured JSON body identifying the refused fraises, so upstream callers (GitHub Actions, curl, monitors) record a loud, retriable failure rather than the previous silent drop. Drain-timeout exits with rc `2` (distinct from install-failure / restart-RPC-failure rc `1`), logs the held lock basenames, and leaves the unit unrestarted for operator intervention. Four new defaulted `webhook.self_upgrade_*` config keys (`drain_timeout_s` = 600, `drain_poll_s` = 1.0, `drain_settle_s` = 2.0, `retry_after_s` = 60) tune the timing; no `fraises.yaml` change is required for existing hosts to pick up the fix. The coordination is correct for `lock_backend=file` (the default); `lock_backend=database` hosts get the dispatch refusal but the drain loop sees no `*.lock` files and proceeds to restart immediately — behaviour for those hosts is no worse than today and a SQL-backed drain helper is tracked as a follow-up. New operator doc at [`docs/operations/self-upgrade.md`](docs/operations/self-upgrade.md) covers the knobs, failure modes, an optional GH Actions retry snippet, and the explicit residual-race scope.

### Changed

- **CLI output is now LLM-friendly by default**. Inspired by [rtk-ai/rtk](https://github.com/rtk-ai/rtk)'s compression strategies, with the flag polarity inverted: rtk opts *into* compact, fraisier opts *out* via `--verbose`. fraisier is increasingly invoked by non-human callers (GitHub Actions runners, webhook subprocesses, Claude Code Bash tool calls, ship pipeline self-invocations); today's Rich-markup output is verbose, ANSI-heavy, and noisy in those contexts. The new default mode strips Rich markup tags from all `console.print(...)` paths (Phase 1 leverage: one `_LazyConsole.print` rewrite covers ~149 call sites in `ship`, `sync`, `_deploy`, and adjacent CLI modules) and routes the structural success events (`Shipped vX.Y.Z`, `PR created: <url>`, `Auto-merge enabled (<method>)`, `Deploy successful!`, `Already up to date`, `Done. PR created/updated`, `Deployment successful`, `Version bumped: X -> Y`) through a new `fraisier._output.success(...)` helper that prefixes each line with `ok ` so LLMs and CI parsers can scan deterministically. Failure paths route through `fraisier._output.failure(...)` which prints `FAILED: <label>` + a focused detail line + the path to a tee'd full log under `~/.local/share/fraisier/logs/<command>-<ts>.log` (XDG-compliant, `0o600` permissions; clean exits delete the log, failures keep it for inspection). Three new global flags wired by `fraisier._output.install_cli_flags`: `--verbose`/`-v` (count flag; `-v` restores today's Rich story, `-vv` adds DEBUG logging, `-vvv` includes full subprocess pass-through), `--json` (one structured payload on stdout, mutually exclusive with `--verbose`), and `--no-tee` (skip the failure log file). Auto-detect *never upgrades* to verbose — `CLAUDECODE=1`, `CI=1`, and absent-TTY environments stay on compact unless the explicit flag is passed, so CI logs never get unexpected Rich noise. **Migration**: workflows wanting today's verbose output should add `--verbose` to their fraisier invocations; new tooling should prefer `--json`. The compact format preserves the key success-line substrings (`Shipped`, `PR created:`, `Deploy successful!`, `Auto-merge enabled`, `Already up to date`, `Done.`, `Deployment successful`, `Deployment triggered successfully`, `Version bumped:`) so existing `grep` patterns in CI workflows continue to match. v0.32.0 extends this treatment to `fraisier doctor`, `preflight`, `scheduled-install`, `status`, and the webhook server's `journalctl` output. New operator doc at [`docs/operations/llm-friendly-output.md`](docs/operations/llm-friendly-output.md) covers the output modes, tee location, the explicit `--verbose` opt-in story, and worked examples for each command.

## [0.29.0] - 2026-05-29

### Added

- **Webhook-driven scheduled install** ([#240](https://github.com/fraiseql/fraisier/issues/240)). After running `fraisier scaffold-install` once per host, webhook deploys of `type: scheduled` fraises now automatically copy declared unit files into `/etc/systemd/system/`, `daemon-reload`, and `enable --now` the timers — no more remembering to ssh in and run `sudo fraisier scheduled-install` after every config change. Manual `scheduled-install` becomes an override (rollback debugging, change-control), not a routine step. Per-fraise drift policy in `fraises.yaml` (`scheduled.auto_install.{on_missing,on_drift}`) controls behaviour when source and dest differ; default `on_drift: fail` aborts the deploy rather than silently overwriting operator hand-edits to `/etc/systemd/system/` (which is operator-editable in a way `app_path` is not). `overwrite` and `skip` are opt-in per-fraise. `deploy_event` grows `drift_overwrites`, `skipped_drift_units`, and `retried_busy` fields so external tooling can surface the structured change records.
- **`fraisier-unit-installer` socket helper** ([#240](https://github.com/fraiseql/fraisier/issues/240)). New root-privileged daemon receives manifest-driven install requests over a Unix socket. Enforces real `SO_PEERCRED` (UID must match the configured `deploy_user`), a render-time allowlist (`--allow <src_prefix>:<dest_prefix>` pairs baked at scaffold time), full TOCTOU defense via snapshotted `(dev, inode)` on each `dest_prefix` + `os.open(dir_fd, basename, O_NOFOLLOW)` on every file open (no `shutil.copy2`), per-op subprocess timeouts (30s `daemon-reload`, 60s per unit-targeting action), 5-minute overall wall-clock cap, and `fcntl.flock`-protected manifest execution so two concurrent deploys can't interleave (second gets `{"status": "busy"}` and retries). Marker-presence runtime gate on `disable_now`/`stop` post-actions prevents a deploy_user from disabling `sshd.service` via a crafted manifest. Manifest size capped at 1 MiB. New `--via-socket` flag on `fraisier scheduled-install` routes the manual command through the helper too, dropping the operator-sudo requirement for that path.
- **`SO_PEERCRED` retrofit across all four socket helpers** ([#240](https://github.com/fraiseql/fraisier/issues/240)). The existing `systemctl-helper`, `scaffold-install-helper`, and `install-helper` had docstrings implying a peer-creds check that the code never actually performed — the v0.28 trust boundary was purely `SocketUser=root, SocketGroup=<deploy_user>, SocketMode=0660` (any process in the deploy group could connect). All three now read `SO_PEERCRED` via the shared `fraisier._peer_creds` module and reject non-matching UIDs. The unit's `ExecStart` carries `--deploy-user <name>` injected by the renderer; the helper resolves to UID at startup via `pwd.getpwnam` (deferred resolution survives renderer/target-host split). A transitional shim (`--deploy-uid` numeric override, falls back to "log a one-time warning, skip the check, continue" when neither flag is passed) keeps pre-v0.29 units on disk working through the upgrade window; v0.30 will make the flag mandatory.
- **`scheduled-install --prune` for orphan removal** ([#240](https://github.com/fraiseql/fraisier/issues/240)). New `*.fraisier-managed` marker convention writes a JSON sidecar (mode 0600, root-owned) next to each fraisier-installed unit, carrying `fraises_yaml_path` (always `Path.resolve(strict=True)`), `fraise_name`, `environment`, `job_name`. `fraisier scheduled-install --env <env> --prune --dry-run` lists units with markers but no current `fraises.yaml` declaration; `--prune --yes` disables/stops them (timer-first ordering so a timer can't fire mid-prune), removes the unit + marker, and `daemon-reload`s once. Per-yaml + per-env scoping (both sides resolved to absolute paths) keeps cross-project hosts safe. Stale markers (corrupt JSON or no paired unit) are classified separately and cleaned up without invoking `systemctl`. Markers are **advisory, not authenticated** — `/etc/systemd/system/` is root-only-write so unprivileged adversaries can't plant fakes; root-side attackers can do anything anyway, so the marker convention is scoped to honest cross-project / cross-env mistakes, not security. v0.28-installed units auto-backfill their markers on the first v0.29 webhook deploy via a new `write_marker` op kind that the client emits for IDENTICAL diffs whose marker is missing on disk (idempotent: re-runs after the marker exists emit no op for that unit). `--prune --via-socket` lands in v0.30 with `RemoveFileOp` + ordered pre-actions in the helper protocol; v0.29's `--prune` runs under operator-typed sudo.
- **Drop the synthesised `<project>_<scheduled-fraise>_<env>.service` from `_collect_allowed_services`** ([#240](https://github.com/fraiseql/fraisier/issues/240)). The systemctl-helper allowlist no longer carries this phantom entry for `type: scheduled` fraises — no such unit exists on disk; the real per-job entries (added in v0.28.0 [#239](https://github.com/fraiseql/fraisier/issues/239)) are what actually need to be reachable. Cosmetic cleanup of the rendered allowlist + the legacy `systemctl-wrapper.sh` allowed-services array.

## [0.28.0] - 2026-05-29

### Added

- **`fraisier scheduled-install` — one-shot bootstrap of `type: scheduled` job systemd units** ([#239](https://github.com/fraiseql/fraisier/issues/239)). When a consumer adds a new `type: scheduled` job to `fraises.yaml`, the unit files land in the deployed worktree at `<app_path>/scripts/systemd/` but never reach `/etc/systemd/system/`. The operator previously ssh'd in, `cp`'d files, ran `daemon-reload`, and `systemctl enable --now <timer>` by hand — for every host, every new job, forever. The new `fraisier scheduled-install --env <env>` reads `fraises.yaml`, walks every `type: scheduled` fraise's `jobs.*`, and for each declared `systemd_service`/`systemd_timer`: compares source bytes against `/etc/systemd/system/<unit>`, copies + chmods 0o644 on `ABSENT`, classifies `DRIFTED` and fails closed (operator must pass `--force` to overwrite — no backup files are left behind), `daemon-reload`s once per call when any write happened, and `enable --now`s each timer that was written. `IDENTICAL` units are left untouched (re-runs are idempotent: zero file writes and zero `daemon-reload` invocations on a converged host). `MISSING_SOURCE` (operator declared a unit in yaml but the file isn't on disk) raises before any mutation. Flags: `--env` (required; lists available envs on omission), `--dry-run`, `--validate-only` (exits 0/1/2 for identical/missing/drifted), `--force` (overwrite drifted), `--yes/-y`, `--verbose/-v` (full unified diffs for drifted), `--fraise NAME` (narrow scope). Runs under operator-typed `sudo` — file copy and `systemctl` invocations both need root, and no new sudoers rule is rendered by `scaffold` for this command. Path-traversal defences run *before* any filesystem mutation: `unit_name` containing `/` or `..` is rejected (`validate_service_name`'s regex `^[a-zA-Z0-9_@.\-]+$` accepts `..` because `.` is in the allowlist, so an explicit substring check guards against that gap), `dest_path.parent` must resolve to `/etc/systemd/system`, and `source_path.resolve()` must be contained under `<app_path>/scripts/systemd/` (blocks a hostile worktree symlinking `scripts/systemd/foo.timer` outside the app dir). No automated CI coverage for the apply phase — `systemctl daemon-reload` and `enable --now` need a real init system; the operator-runtime contract is verified by the manual smoke checklist in the PR description only. Enumeration, classification, CLI surface, and the helper-allowlist fix below are fully unit-tested.
- **`_collect_allowed_services` now includes scheduled-job systemd units** ([#239](https://github.com/fraiseql/fraisier/issues/239)). The systemctl-helper allowlist (`fraisier/scaffold/renderer.py`) walked each fraise's environments but never descended into `jobs.*`, so the `systemd_service` / `systemd_timer` names declared on `type: scheduled` fraises' jobs were absent from the helper allowlist. The webhook-driven `ScheduledDeployer` runs unprivileged through this helper socket, so any newly-declared scheduled unit was rejected at deploy time until the operator separately re-ran `scaffold-install` — defeating the seamless-redeploy property webhook deploys are supposed to provide. NOT [#218](https://github.com/fraiseql/fraisier/issues/218) (which was the missing webhook unit, closed in v0.22.2); this is a separate, previously-untested gap surfaced by #239's work. **Staleness caveat**: the change updates the *generator*; the rendered `/etc/systemd/system/fraisier-<project>-systemctl-helper.service` on a target host is a separate artefact that only refreshes when `scaffold-install` runs. After declaring a new `type: scheduled` job, the operator must run `fraisier scaffold && fraisier scaffold-install --yes && sudo fraisier scheduled-install --env <env>` in that order. Skipping the middle step leaves the helper carrying the old allowlist; webhook-driven redeploys of the new timer will then be rejected until `scaffold-install` runs. Documented in `docs/cli-reference.md` under the `scaffold-install` "Adding a type: scheduled job" subsection.

### Deferred / out of scope

- `fraisier scheduled-install --prune` (marker-file-based orphan removal) — deferred to a follow-up issue. The hard part is "fraisier-owned naming pattern"; the design wants more data on the post-install path before committing to a marker-file convention.
- Webhook-driven install — letting `ScheduledDeployer.execute()` invoke the install path on first sight of a new unit, so operators never need to run `scheduled-install` by hand. Worth designing after a few cycles of operating the manual command.
- Generalising `scaffold_install_helper.py` to accept install-job manifests so this command could run unprivileged via socket. Larger redesign; bare `sudo fraisier scheduled-install` is the right MVP shape.

## [0.27.1] - 2026-05-29

### Added

- **Documented "bring-your-own batched releases" workflow** ([#234](https://github.com/fraiseql/fraisier/issues/234)). New [`docs/release-strategies.md`](docs/release-strategies.md) explains how to pair fraisier with [release-please](https://github.com/googleapis/release-please) (or any equivalent batcher) so feature PRs land code only via `fraisier ship --no-bump`, and a single release PR accumulates the version bump and CHANGELOG. Includes a working release-please GitHub Actions example, a trade-off table against the default per-PR workflow, and notes on how `--wait-deploy` and `fraisier sync` behave in each. No `release_strategy` yaml field is added; the design memo for that proposal (#234) is summarised in the doc page itself — the existing `--no-bump` flag plus a release-please workflow file is sufficient, and committing the schema surface is premature without adoption data.
- **`fraisier ship --no-bump --wait-deploy` now prints an explanatory note** before the health poll: `--no-bump: no version change — polling vX.Y.Z to confirm the current redeploy stays healthy. A later release-PR merge (if any) produces a separate deploy.` Operators running a bring-your-own release-please workflow could otherwise mistake the immediate health-poll success for the release-PR-triggered deploy they were expecting; the note makes the semantics explicit. `_trigger_deploy_for_current_branch` gained a keyword-only `no_bump` parameter; default `False` preserves the per-PR path's output verbatim.

## [0.27.0] - 2026-05-28

### Added

- **`fraisier ship` detects version-bump races against origin at push time** ([#232](https://github.com/fraiseql/fraisier/issues/232)). Two concurrent `fraisier ship` invocations starting from the same base both computed the same next version locally; the second to finish pushed a duplicate-version branch whose PR was `mergeable=CONFLICTING`, auto-merge never fired, and nothing paged anyone. After `run_verify_phase` succeeds and immediately before `git commit`, ship now runs `git fetch --quiet origin <race-branch>` (30 s timeout) and re-reads the `version` field from `pyproject.toml` at `origin/<race-branch>`. The race branch is the PR target when `--pr` is set (falls back to `ship.pr_base` in `fraises.yaml`) — the race is on the destination, not the working feature branch — else the current branch. When origin no longer matches the version observed at start, ship rolls back the on-disk pyproject bump (`git checkout HEAD -- pyproject.toml`) and exits 1 with `✗ Version race detected.` naming both versions and a copy-pasteable rebase recipe (`git pull --ff-only` on the base, `git rebase` on the working branch, re-run `fraisier ship <bump-kind>`). For `--no-bump` re-ships the recovery message tells the operator to decide whether to abandon or pick a new version, since re-shipping at the stale version is regressive. The check runs in both the pipeline and legacy ship paths; `--dry-run` skips it (no real push); `--no-deploy` does not skip it (still pushes, race still matters). Cost: one `git fetch` (~1 s) on a ~10-minute ship. "Branch missing on origin" (first push) degrades silently. Other fetch failures (network blip, auth, timeout) print a yellow `Warning:` and proceed — a flaky network shouldn't block ship.

## [0.26.1] - 2026-05-28

### Fixed

- **`fraisier sync` now propagates source-side deletions when target is unchanged** ([#235](https://github.com/fraiseql/fraisier/issues/235)). `git merge` doesn't surface "source deleted X, target never touched it" as a UU-style conflict — it silently keeps target's copy, so the sync PR carried the deleted file forward and the next deploy still saw the legacy file. A new `_propagate_source_deletions` pre-pass runs after `git merge --no-commit` and before the existing conflict loop: for each path in the merge-base→source `--diff-filter=D` list that target hasn't modified since merge-base, `git rm` mirrors the deletion onto the sync branch. Files that target *did* modify since merge-base are left for the operator (the existing tier-1 auto-resolver still handles the source-deleted-target-modified conflict case via `cat-file -e`). Surfaces as `Auto-resolved (source deletion): <path>` in the operator output.
- **`fraisier sync --prefer-source` now always creates the merge commit** ([#233](https://github.com/fraiseql/fraisier/issues/233)). When the conflict resolver auto-resolved every file back to source's version (the sync branch's tip), the index after `git add` was byte-identical to HEAD, the old `_commit_if_staged` helper's `git diff --cached --quiet` guard skipped the commit, MERGE_HEAD stayed set, and `git push` silently dropped the merge parent. GitHub then marked the PR `mergeable=CONFLICTING` and the CI sync workflow re-ran the merge and re-discovered the conflicts — the operator saw green local output but a stuck PR. The new `_commit_merge_or_staged` helper detects MERGE_HEAD via `git rev-parse --verify --quiet MERGE_HEAD` and commits unconditionally during a merge — git is happy to create a merge commit with no tree diff, which is exactly what records both parents. The non-merge fallback path keeps the original commit-if-staged semantics so empty commits outside a merge remain refused.
- **`fraisier sync` aborts before push if HEAD isn't a merge commit** ([#233](https://github.com/fraiseql/fraisier/issues/233) Layer 2 defence-in-depth). A new `_assert_merge_finalized` pre-push assertion verifies that `git log -1 --pretty=%P HEAD` reports at least two parent SHAs (so octopus merges with ≥3 parents pass too) *and* `MERGE_HEAD` is cleared. If either invariant is broken (a future code path skips the commit, a corrupt merge state, …) the push is refused with `✗ Sync abort: auto-resolve completed but HEAD is not a merge commit` rather than silently producing a CONFLICTING PR.
- **Deletion-propagation log no longer claims success when `git rm` fails** (post-review polish on #235). When the underlying `git rm` exits non-zero (submodule pathspec, sparse-checkout exclusion, …), the operator no longer sees `Auto-resolved (source deletion): <path>` followed by an unchanged index. The path is omitted from the propagation log and a `Warning: could not propagate deletion of <path>: <git stderr>` line is printed instead. Sync continues with the unresolved deletion still pending; downstream checks (the conflict loop, the pre-push merge-commit guard) handle the remainder.
- **`fraisier sync` surfaces a clear error if `git commit` fails mid-merge** (post-review polish on #233). `_commit_merge_or_staged` now catches `subprocess.CalledProcessError` from the underlying `git commit` and prints `✗ Sync abort: git commit failed during {merge finalization | pre-merge commit} (exit N). Inspect git status …` before exiting. The outer cleanup still resets the working branch and deletes the half-built sync branch; the new message just replaces the previous opaque traceback.

## [0.26.0] - 2026-05-27

### Added

- **`fraisier.introspection` — subcommand → config-section map + `!envvar` walker** ([#221](https://github.com/fraiseql/fraisier/issues/221), foundation for bundle B). Internal API that answers "if I ran `fraisier <subcommand>`, which YAML paths would it touch, and which `!envvar` refs would be reachable?" without running the subcommand. `ConfigPath` (dotted globbing), `EnvVarRef` (named tuple of name / yaml_path / is_set), `reachable_envvars(config, subcommand, *, fraise, environment)`. Walker never resolves `LazyEnv` — only inspects placeholders. A drift-guard test asserts every registered CLI command is either in `SUBCOMMAND_CONFIG_SECTIONS` or in `COMMANDS_WITHOUT_CONFIG_ACCESS`.
- **"Reads envvars:" section in every subcommand `--help`** ([#221](https://github.com/fraiseql/fraisier/issues/221) item 2). Click `format_epilog` hook derives the listing from the introspection map and the loaded config. Marks unset variables with `[unset]`. Renders a graceful placeholder when no `fraises.yaml` is discoverable. Verified safe across both `fraisier <cmd> --help` and `fraisier --config X <cmd> --help` invocation orders via a Cycle-0 spike before designing.
- **`fraisier env-check <subcommand>`** ([#221](https://github.com/fraiseql/fraisier/issues/221) item 3). Standalone preflight that prints which env vars a given subcommand would read and which are currently unset. Designed for CI gates: exit 0 if all set, 1 if any unset, 2 if subcommand invalid. `--format text` (rich.Table) or `--format json` for piping. `--required-only` filters to unset variables. `--fraise` / `--environment` narrow scope.
- **`fraisier doctor`** ([#221](https://github.com/fraiseql/fraisier/issues/221) item 4). Host-wide self-diagnosis independent of any particular fraise; answers "is this install OK to use?" Pluggable check registry with seven shipped checks: `python_version`, `fraisier_version`, `confiture_version`, `fraises_yaml_loadable`, `fraises_yaml_resolves` (uses the introspection walker), `secrets_env_readable`, `helper_sudoers` (stat-only — never invokes `visudo`, never parses sudoers syntax; byte-diffs against the expected fragment via `fraisier.scaffold.sudoers_diff` when content is readable). Each check is side-effect-free and isolated — one failing check never aborts the rest. `--format text|json`, `--check NAME` (repeatable) for filtering, `--skip-network` for offline environments. Exit codes: 0 / 1 / 2 for pass / fail / warn-only. Documented in `docs/doctor.md`.
- **`--format json` on `ship` (dry-run) and `deployment-status`** ([#221](https://github.com/fraiseql/fraisier/issues/221) item 6). New shared `--format text|json` option pattern via `fraisier/cli/_json.py`. `fraisier ship <bump> --dry-run --format json` emits a structured `{version: {old, new, bump_type}, dry_run, create_pr, pr_base, auto_merge, ...}` payload suitable for piping into `jq`. `fraisier deployment-status --json` is preserved as a hidden deprecated alias for `--format json`; the legacy flag emits a one-time per-process stderr warning. Other commands' existing `--json` flags are left untouched in this release — migration of the remaining ~10 sites will follow as a separate change.



### Added

- **Worked-example epilogs on every `--help` body, plus a `ship` flag-interaction matrix** ([#221](https://github.com/fraiseql/fraisier/issues/221) item 1). Every subcommand under `fraisier ...` now ends its `--help` with at least two `fraisier ...` example lines so an agent or operator can grok flag interactions without source-reading. `ship --help` additionally enumerates the `--pr` / `--auto-merge` / `--wait-deploy` / `--no-deploy` / `--no-bump` / `--skip-checks` relationships in a single block. A new `tests/test_help_epilogs.py` parametrizes over every leaf command in `fraisier.cli.main.main` and asserts the contract holds — drift catches a missing epilog at CI time.
- **Per-instance `recovery_hint` on framework errors, surfaced into `str(err)`** ([#221](https://github.com/fraiseql/fraisier/issues/221) item 7). `FrameworkError.__init__` accepts a `recovery_hint` kwarg; when set, `str(err)` renders the hint as a trailing `Recover with: <hint>` line. A new `fraisier.errors.RECOVERY_HINTS` catalog supplies canonical strings keyed by scenario tag (`migration_preflight`, `migrate_partial`, `health_check_unhealthy`, `rollback_failed`, `deploy_timeout_unknown_phase`) so wording stays consistent across raise sites. The `MigrationPreflightError` raise site in `fraisier/strategies/_restore.py` is wired through to the canonical hint — the exact incident the issue references. CLI error rendering picks up the trailing line for free since handlers interpolate `str(exc)`. Empty-string explicitly suppresses the line.
- **`docs/webhook-protocol.md`** ([#221](https://github.com/fraiseql/fraisier/issues/221) item 5). Public contract for the JSON payload fraisier POSTs to `type: webhook` notification destinations. Documents every `DeployEvent.to_dict()` field, all four `event_type` values, the operator-supplied header auth pattern (fraisier does not HMAC-sign outbound notifications — the inbound `_verify_signature` machinery is unrelated), stability guarantees, three worked examples covering `failure` / `rollback` / `success`, and idempotency semantics. A new `tests/test_docs_webhook_protocol.py` parses every fenced JSON block in the doc and asserts every documented field is emitted by `DeployEvent.to_dict()` (and vice-versa) so doc and code can't silently drift.

## [0.24.0] - 2026-05-27

### Added

- **`scaffold-install` now diffs the current `/etc/sudoers.d/<project>` against the rendered fragment and warns about rules that would be removed** ([#224](https://github.com/fraiseql/fraisier/issues/224)). Previously the install silently overwrote the target file, so any operator-added rule (workarounds, non-fraisier components' rules, leftover entries from prior fraisier versions) silently disappeared on next `scaffold-install`. The wrapper now reads the current sudoers file via `sudo cat` (piggybacking on the existing sudo timestamp — no extra password prompt in practice), diffs against the rendered fragment using a line-set comparison that ignores comments and normalizes whitespace, and prints a clearly-formatted list of rules that would be removed. In interactive mode the existing `Proceed with installation?` confirm covers both the install plan and the sudoers diff — there is deliberately no second prompt. In `--yes` / `--dry-run` / `--validate-only` modes the diff still prints (`--yes` opts out of the prompt, not out of visibility). The check is silently skipped when `/etc/sudoers.d/<project>` doesn't exist yet (fresh installs).
- **`scaffold-install --strict-sudoers` flag** for CI/automation that should fail loud on any sudoers removal. Exits with code 3 (distinct from generic `1` and user-abort `2`) when rules would be removed OR when the current sudoers state can't be read — "couldn't verify" is treated as failure under strict, not silently as "no changes". Naming is deliberately per-resource: future nginx/systemd safety nets get sibling flags (`--strict-nginx`, ...) rather than a single coarse `--strict-overwrites`.
- **New module `fraisier.scaffold.sudoers_diff`** — pure-function `diff_sudoers(current, new) -> SudoersDiff` with `added` / `removed` rule lists and a `has_changes` property. Stdlib-only, no I/O, fully unit-tested.

## [0.23.1] - 2026-05-27

### Fixed

- **`scaffold-install` no longer crashes with an unhandled `PermissionError` on `Path.exists()` / `is_file()` / `chmod()`** ([#222](https://github.com/fraiseql/fraisier/issues/222)). On hosts where a parent directory of the generated `install.sh` isn't traversable by the invoking user, `Path.exists()` propagates `EACCES` as `PermissionError` rather than returning `False`. `is_file()` has the same failure mode. The wrapper now treats any `OSError` from those probes as "can't see the file" and prints the friendly "not found or not readable" error instead of a traceback. `chmod(0o755)` is similarly hardened: when the file is owned by another user the chmod is allowed to fail silently as long as the file is already executable (the common case for a freshly-generated script).

### Changed

- **`scaffold-install` failure messages now include the install.sh exit code and a copy-pasteable rerun command** ([#225](https://github.com/fraiseql/fraisier/issues/225)). The previous "Review the output above for details" line was misleading when no output existed (the wrapper inherits stdio, so a quiet `install.sh` produces no preceding output). Failures now print the actual exit code (`Preview exited with code 42` / `Validation exited with code 42` / `Installation failed (exit code 42)`) and a verbose+tee command the operator can paste to reproduce with a persistent log: `sudo /opt/<project>/scripts/generated/install.sh <flags> --verbose 2>&1 | tee /tmp/install.log`. `--verbose` is added only when not already present in the original invocation. The success path is unchanged. No behavioral change to subprocess invocation — this is strictly an error-message UX fix.

## [0.23.0] - 2026-05-26

### Changed

- **Lazy `!envvar` resolution** ([#220](https://github.com/fraiseql/fraisier/issues/220)). Env vars referenced via `!envvar` are now resolved at consumption time, not at config load. Subcommands that don't enter a section (`fraisier --help`, `fraisier --version`, `fraisier ship --help`, `fraisier ship patch --pr ...`, `fraisier list`) no longer require those env vars to be set. Resolution failures raise `ConfigurationError` (or the consumer's wrapping exception, e.g. `SmokeTestError` for smoke probes) with a message that names the full dotted YAML key path of the offending placeholder — `fraises.<name>.environments.<env>.smoke_tests[0].headers.Authorization` instead of an opaque `KeyError: 'SMOKE_TEST_JWT'`.
- **Read-each-access semantics for `!envvar`.** Each consumption of a `!envvar` field re-reads `os.environ`; there is no resolution cache. Previously the value was baked into the loaded config dict at parse time. The one-shot CLI invocation is unaffected; long-running consumers (the webhook daemon, tests using `monkeypatch.setenv`) now observe env-var mutations made after `FraisierConfig` construction.
- **Section-lazy validation.** Deep section validators (`fraises`, `notifications`, `hooks`) now run on first access of the matching property, not at `FraisierConfig.__init__`. Stage 1 of load is restricted to cheap structural / cross-reference checks (`servers`, `branch_mapping`, `service_manager`). Callers that depended on eager load failure for a specific section should use `fraisier validate` or access the relevant property explicitly.
- **`fraisier validate` semantics.** Default validate traverses every section and reports structural errors but does NOT resolve `!envvar` references — CI workflows that lint YAML shape without secrets are first-class. Pass `--resolve-envvars` to opt into the previous eager-resolution behavior (recommended for pre-deploy CI gates that need every secret materialized).
- **`fraisier validate --json` placeholder output.** Unresolved `!envvar` fields in dump output now appear as `"<envvar:NAME>"` placeholders rather than resolved values. Downstream JSON parsers should not assume resolved secrets in `validate --json` output.
- **YAML anchor / alias path tracking.** When an `!envvar` node is anchored and reused (`&shared !envvar X` … `*shared`), the resolution error names the *first* location encountered during the depth-first walk, not all of them. Operators diagnosing a shared anchor see only one of the use sites. PyYAML constructs each anchored node once, so this is the only stable single-path attribution available.

### Added

- **`fraisier validate --resolve-envvars` flag.** Walks the parsed config tree, resolves every reachable `LazyEnv`, and collects errors. Each unset variable surfaces with its env var name AND the YAML key path where it was declared. Shared LazyEnv instances (anchors / aliases) are resolved once per invocation.
- **`LazyEnv` placeholder and `to_str()` boundary helper** exported from `fraisier.config`. Plugin and external-callsite authors handling config values should call `to_str()` at any non-trivial consumer boundary (subprocess argv, HTTP headers, file paths). `LazyEnv` carries the env var name and YAML path for diagnostics; its `__repr__` never resolves, so logging a raw placeholder cannot leak the secret.

### Breaking

- **`format: !envvar X` rejected for token providers.** The token-provider `format` field must now be a literal string. Migration: replace `format: !envvar BEARER_FORMAT` with the literal pattern, e.g. `format: "Bearer {token}"`. Rationale: `format` is a `str.format`-style template whose `{token}` placeholder must be visible at config-load time for the placeholder-validity check; lazy resolution would defer that check until deploy time, by which point the template error is harder to diagnose.

## [0.22.2] - 2026-05-23

### Fixed

- **Webhook self-upgrade now surfaces helper allowlist rejections in the journal** ([#218](https://github.com/fraiseql/fraisier/issues/218)). The scaffold-template fix landed in 0.18.0 (`fraisier-{project}-webhook.service` is unconditionally prepended to the helper allowlist by `_collect_allowed_services`), so any host re-scaffolded on 0.18.0+ already self-upgrades end-to-end. Hosts originally bootstrapped before 0.18.0 still carry a stale `/etc/systemd/system/fraisier-{project}-systemctl-helper.service` whose `ExecStart` argv omits the webhook unit — `uv tool install` upgrading the binary doesn't rewrite that file — so the detached worker's restart RPC silently fails, recorded only in `/var/lib/fraisier/self-upgrade/<project>-<ts>.log`.
- **Pre-flight check in `maybe_self_upgrade`.** Before spawning the detached worker, the parent webhook now sends a read-only `is-active` RPC for its own service unit (`fraisier/webhook_self_upgrade.py:_preflight_helper_allowlist`). On a `service not allowed` rejection the webhook logs a WARNING **in its own journal** naming the cause and the remediation — `fraisier scaffold && fraisier scaffold-install --yes` — and skips the upgrade entirely (avoiding the half-state where the binary is upgraded but the process isn't). Operators watching `journalctl -u fraisier-<project>-webhook.service` see the actionable error on the next deploy attempt instead of having to discover the per-event log file.
- **Narrow scope.** Empty `FRAISIER_SYSTEMCTL_SOCKET` (install-only mode) and transient `ConnectionRefusedError` (startup races) fall through unchanged — those are non-actionable here and let the existing worker behaviour log its own per-event failure.

## [0.22.1] - 2026-05-23

### Fixed

- **Deploy daemon now finds `fraisier` under `uv tool install`** ([#216](https://github.com/fraiseql/fraisier/issues/216)). `BaseDeployer._get_fraisier_executable()` is replaced by a layered, cached resolver (`fraisier/deployers/base.py:_resolve_fraisier_executable`) that probes, in order: the `sys.executable` sibling (correct by construction for `uv tool install`, venv, pipx, and system-package layouts), `shutil.which("fraisier")`, then a hardcoded fallback list expanded to cover `~/.local/bin/fraisier` and `~/.local/share/uv/tools/fraisier/bin/fraisier`. Candidates are accepted only when they are regular files (or symlinks to one) with the executable bit set, so directories and broken symlinks no longer slip through. Lazy probe iteration means the happy path resolves with a single `stat(2)` — `$PATH` is not consulted when the sibling matches. The resolver is cached for the process lifetime (`functools.cache`); since the deploy daemon restarts after every self-upgrade, the cache cannot outlive a relocation of the binary it points at.
- **Self-diagnosing failure mode.** When no candidate resolves, the raised `RuntimeError` lists every probed location by name (`sys.executable sibling`, `$PATH`, each fallback path) plus the current `sys.executable` and a remediation hint (`uv tool install fraisier`, or symlink workaround). The journald entry is now actionable without re-running with `-v`.
- **Operator observability when the sibling probe misses.** When resolution falls back past the sibling, an `INFO` line is emitted once per process naming the strategy that succeeded and instructing the operator to re-run `uv tool install fraisier` to bring the daemon's Python and the `fraisier` CLI back into lockstep. The `ERROR` swallowing in `APIDeployer._sync_config_if_needed` is unchanged, so transient discovery anomalies still do not fail the deploy.

## [0.22.0] - 2026-05-22

### Added

- **Pluggable token providers for `smoke_tests`** ([#215](https://github.com/fraiseql/fraisier/issues/215)). New optional `token_provider:` block per smoke test acquires a short-lived bearer credential at deploy time, then injects it into the configured `header` using `format` (default `"Bearer {token}"`). Closes the gap where a long-lived JWT in `os.environ` doesn't fit — vault-issued tokens, OIDC machine clients, federated assume-role workflows. Three provider types are built in:
  - **`exec`** — runs a configured `command` (typed as a list of strings, invoked with no shell) and uses stdout (trailing newline stripped). Non-zero exit, timeout, or unexpected failure raises `DeploymentError` naming the exit code; the subprocess stderr tail is emitted at DEBUG only (never in the exception message, since a `set -x` wrapper could leak the token there). `argv[0]` logs at INFO; full argv at DEBUG; the resolved token never appears in any log line. `cwd` and `env_passthrough` are deferred to a later release and are **rejected at config-load time** if set — the subprocess inherits the deploy user's environment (same envelope as `post_migrate`).
  - **`oauth2_client_credentials`** — POSTs `grant_type=client_credentials` to `token_url` with `client_id`, `client_secret`, and optional `audience` / `scope`. Returns the response's `access_token`. Non-2xx, missing `access_token`, or network errors raise `DeploymentError`; the response body is never echoed in the error message (some IdPs include the `client_secret` in error envelopes). `client_secret` is redacted in all log lines.
  - **`oauth2_refresh_token`** — POSTs `grant_type=refresh_token` with `client_id` and `refresh_token`. Rotated `refresh_token`s in the response are **discarded** — fraisier never writes to your secrets store; rotation is the operator's responsibility.
- **`fraisier/token_providers.py`** — abstract `TokenProvider` base plus one concrete frozen dataclass per type: `ExecTokenProvider`, `Oauth2ClientCredentialsTokenProvider`, `Oauth2RefreshTokenProvider`. Each subclass carries only its own type-specific fields (no `None`-typed sentinels for sibling-type fields) and owns its `.resolve()` method. `parse_token_provider(raw)` dispatches on the YAML `type:` to the matching subclass. Pure-structural parse, never shells out or hits the network at config-load time. `materialize_test_headers(tests)` in `fraisier/smoke_tests.py` resolves each provider instance at most once per deploy (cache keyed on `id(provider)`); smoke tests sharing a `token_provider:` block via a YAML anchor (`&p` / `*p`) get the same token. Plain YAML duplication of the block produces distinct instances and distinct resolution calls — use anchors when sharing matters. The deploy pipeline enters via `smoke_tests.resolve_and_run(tests)`, which sequences materialization and execution and surfaces the two failure modes as distinct exception classes (`DeploymentError` vs `SmokeTestError`).
- **Header collision check.** A smoke test that declares both `headers.<X>` and a `token_provider.header=<X>` is rejected at config-load time with `ConfigurationError`. Comparison is case-insensitive per RFC 7230.
- **Strict `token_provider:` schema.** Unknown keys (typos, the deferred `cwd` / `env_passthrough` options, fields valid on a different provider type) are rejected at config-load time with the valid-key list for the declared type. Prevents silent no-ops at deploy time.
- **`format` placeholder validation.** The `format` value must contain the literal `{token}` placeholder and no other placeholders. A `format: "Bearer ABC"` would silently drop the resolved token; a `format: "Bearer {access_token}"` would `KeyError` mid-deploy. Both shapes fail at config-load now.

### Changed

- **`load_smoke_tests` now raises `ConfigurationError` instead of `ValueError`** for all schema errors (unknown `method`, unknown `on_failure`, malformed JSONPath, relative URL without base, unknown `token_provider.type`). The `_validate_smoke_tests` wrapper in `fraisier/config/_validation.py` catches both classes during the transition. Brings `smoke_tests.py` in line with the rest of `fraisier/config/`, which has always raised `ConfigurationError`. Callers catching `ValueError` from `load_smoke_tests` should switch to `ConfigurationError`.

### Upgrade notes

- Opt-in: a smoke test without a `token_provider:` block keeps v0.21.x behavior — the static `Authorization: !envvar X` header flows through verbatim. No deployment changes for users not using the new feature.
- A v0.22.0 fraises.yaml that uses `token_provider:` requires v0.22.0+ fraisier to parse. Roll forward, not back, once a provider is configured.
- Provider runtime failures (exec script crash, IdP 401, network error) raise `DeploymentError` and **halt** the deploy with `status=failed`. By this point migrations have run and the service has restarted on the new code; a transient IdP issue is not a code regression, so the previous version is **not** automatically restored — operators investigate and re-deploy. (Code regressions are still caught by `run_smoke_tests`'s `on_failure: rollback` default, which is unaffected by this change.)
- `exec` subprocess `stderr` is **no longer included** in the raised `DeploymentError` message: a wrapper with `set -x` would otherwise leak the token to the deploy journal. Operators who need the stderr tail can re-run with `FRAISIER_LOG_LEVEL=DEBUG`.
- See `fraises.example.yaml` and `docs/deployment-guide.md` for worked examples.

## [0.21.1] - 2026-05-22

### Fixed

- **`fraisier sync` is now idempotent on retry** ([#213](https://github.com/fraiseql/fraisier/issues/213)). Re-running after a previous interrupted or completed sync no longer fails:
  - The local sync branch is force-created (`git checkout -B`), so a stale branch from an interrupted prior run is silently overwritten by the fresh checkout. Sync branches are fraisier-owned end-to-end; any commits on them are re-derived from `origin/<source>` + pre-merge on every run.
  - After pushing, fraisier checks for an existing PR for the sync branch via `gh pr view`. When the prior PR is OPEN, it re-enables auto-merge (idempotent for `--squash`) on the existing PR instead of failing on `gh pr create`. The PR URL appears in the success message as `PR updated and auto-merge enabled: <url>`.
  - When the prior PR is CLOSED or MERGED, fraisier opens a fresh PR (GitHub allows reusing a head ref after closure). The prior PR URL is logged for operator context.

### Upgrade notes

- A user who has manually committed to a sync branch will lose those commits on the next `fraisier sync` invocation (the new `-B` overwrites the local branch). Sync branches were already documented as fraisier-owned; if you want to keep commits on a sync branch, push them to a non-sync ref.

## [0.21.0] - 2026-05-22

### Added

- **Authenticated smoke tests** ([#204](https://github.com/fraiseql/fraisier/issues/204) PR B). New `smoke_tests:` list runs configured HTTP requests with bearer credentials and JSONPath assertions immediately after the unauthenticated `/health` poll succeeds. Closes the class of regressions where a new table or `CREATE OR REPLACE VIEW` slips past unauthenticated `/health` and only fails when authenticated traffic hits. Each test takes `method`, `url` (absolute, or relative — joined onto `health_check.url`), `timeout`, `headers`, optional `body`, an `on_failure` policy (`rollback` default, `halt`, or `warn`), and a list of `assert` entries. JSONPath is the minimal `$.dotted.path` subset — no `$..foo` recursion, no array indexing, no wildcards (rejected at config-load time with a clear "use $.dotted.path only" message).
- **`fraisier/smoke_tests.py`** — `Assertion`, `SmokeTest`, `SmokeTestError`, `_walk_json_path`, `load_smoke_tests`, `run_smoke_tests`. HTTP via `httpx.Client`. `Authorization`, `Cookie`, and `X-API-Key` header values are redacted in log output.
- **`!envvar` YAML tag** in `fraises.yaml`. Values like `Authorization: !envvar SMOKE_TEST_JWT` are resolved from `os.environ` at config-load time; missing variables raise `ConfigurationError` immediately. Implemented as a `yaml.SafeLoader` subclass so safety guarantees are preserved.

### Upgrade notes

- Opt-in: a fraise without a `smoke_tests:` block is unchanged.
- `rollback` is the default `on_failure`: an authenticated probe that fails after `/health` passes is by definition a regression the unauthenticated probe missed — the safest default is to restore the previous version.
- `halt` is for cases where rolling back would be more disruptive than serving a partially-broken version (rare; typically only useful when the failure points to *external* state).
- Smoke tests run before the success result is constructed, so a rollback or halt failure is recorded as `status=failed` in `tb_deployment` with the smoke-test error message.
- See `fraises.example.yaml` for the config block shape.

## [0.20.0] - 2026-05-22

### Added

- **Post-migration SQL hooks** ([#204](https://github.com/fraiseql/fraisier/issues/204)). New `database.post_migrate:` list runs configurable SQL files between `confiture migrate up` and the service restart — typically the project's idempotent `db/7_grant/*.sql` sweep, but any cross-script reconciliation (post-migration ACL fixups, default-value sync) fits the slot. Each entry takes exactly one of `sql_dir` (runs all `*.sql` lexicographically) or `sql_file` (single file), plus an `on_error` knob (`halt`, default — raises `DeploymentError` and aborts before the service restart, so no rollback is needed; or `warn` — logs and continues). Closes the gap that lets a new table without grants slip past unauthenticated `/health` and fail under authenticated traffic.
- **`fraisier/post_migrate.py`** — `PostMigrateStep`, `load_post_migrate_steps(database_config, *, app_path)`, `run_post_migrate_steps(steps, *, database_url, runner)`. psql shellout uses `["psql", database_url, "-v", "ON_ERROR_STOP=1", "-f", str(sql_file)]`.

### Upgrade notes

- Opt-in: a fraise without a `database.post_migrate` block is unchanged.
- The hook runs **before** the service restart. A `halt` failure aborts the deploy with `status=failed` and leaves the previous service version serving — there is nothing to roll back because nothing was restarted yet.
- The SQL files run under the `database.database_url` role (the same role confiture uses for the migration). This is intentional: drift from a non-owner `CREATE OR REPLACE` is the specific bug the hook closes.
- See `fraises.example.yaml` for the config block shape.

## [0.19.1] - 2026-05-22

### Added

- **`fraisier trigger-deploy` prints the duration estimate before dispatching** ([#201](https://github.com/fraiseql/fraisier/issues/201) follow-up). Human operators now see `Estimated completion: ~Nm (history|fallback, N samples)` immediately above `Deployment triggered successfully`, closing the gap between the webhook surface (which already carried the estimate) and the CLI surface. Best-effort: any estimator failure (missing local fraisier DB, import error, etc.) is swallowed so the deploy still dispatches.
- **`tb_deployment.db_size_mb` is now populated** ([#201](https://github.com/fraiseql/fraisier/issues/201) follow-up). After each successful deploy with a configured `database.database_url`, fraisier samples `SELECT pg_database_size(current_database())` via `psql` and stores the byte count converted to MB. Lights up the fallback path of the duration estimator (which already knew how to use `db_size_mb` — it just got `None` before). Best-effort: psql failures, missing `database_url`, or unparseable output leave the column NULL. The estimator continues to work via its per-strategy floor — only the size-aware scaling is lost. Debug-level log entries carry a password-redacted form of the URL so misconfigured deploy roles are diagnosable from logs.

### Internal

- **Shared estimate helpers in `fraisier/duration_estimate.py`** — `build_estimate`, `to_dispatch_dict`, `format_estimate_line`. The webhook surface (`webhook._build_estimate`) and the new CLI surface both consume these; the previous in-module copy in `webhook.py` is gone.
- **`fraisier/dbops/sizing.py`** — `query_database_size_mb(database_url, *, runner)` standalone helper. One consumer (`_complete_db_record`); kept separate from `dbops/operations.py` for test focus.

### Upgrade notes

- No schema migration. The `db_size_mb` column already existed (introduced in v0.19.0); this release only changes the write path.
- The new sampling adds one `psql` round-trip per successful deploy. On databases with millions of relations `pg_database_size` can take 1-2 seconds; on typical sizes the cost is negligible against a multi-minute deploy.
- Deploy roles that cannot CONNECT to the **app DB** (only the maintenance DB) will see `db_size_mb` stay NULL silently. The estimator's fallback path still works, but the history-aware path never benefits. Check the debug log for `query_database_size_mb: psql failed` entries if estimates do not improve over time.

## [0.19.0] - 2026-05-21

### Added

- **Deployment duration estimates in webhook responses** ([#201](https://github.com/fraiseql/fraisier/issues/201)). Webhook dispatch responses now carry `estimated_duration_s`, `estimated_ready_at` (UTC), and `estimate_confidence` (`"history"` or `"fallback"`) for each triggered deployment that has a `database.strategy`. Agentic and human callers can use these to size their `sleep`/poll loops at trigger time instead of guessing.
- **`tb_deployment.strategy` + `tb_deployment.db_size_mb` columns**. Recorded per successful deploy via `complete_deployment(..., strategy=..., db_size_mb=...)`. Legacy installs are migrated in place via idempotent `ALTER TABLE ... ADD COLUMN`. ETL and docker_compose fraises (no database section) record `strategy=NULL` and are excluded from the estimator.
- **`FraisierDB.get_successful_deploy_durations(*, fraise, environment, strategy, limit)`**. New repository method consumed by the estimator; returns the most recent successful deploy durations filtered by the trinity, excluding NULL durations and non-success rows.
- **`fraisier/duration_estimate.py`** — `estimate_duration(db, *, fraise, environment, strategy, db_size_mb)` returns an `EstimateResult(seconds, confidence, samples_used)`. Uses the median of the most recent up-to-5 successful runs (with a 1.20 buffer) when ≥3 samples exist, otherwise falls back to a per-strategy seconds-per-MB rate clamped to a per-strategy floor (180s rebuild, 120s restore_migrate, 30s migrate, 60s for unknown strategies). Wrapped in `try/except` so a flaky history store cannot block a deploy.

### Upgrade notes

- Schema additions are additive; no migration required beyond starting the upgraded fraisier process (which runs the `ALTER TABLE` step on first connect).
- The CLI surface (`fraisier trigger-deploy` printing `Estimated completion: ~Nm`) is deferred to a follow-up PR — the webhook surface is the higher-value one for agentic callers and the CLI version can land independently once this lands.
- `db_size_mb` is reserved for future use; values are recorded as NULL today. Plumbing it through requires a `pg_database_size()` query before each deploy.

## [0.18.0] - 2026-05-21

### Added

- **Webhook self-upgrade when deployed pyproject pins a newer fraisier** ([#162](https://github.com/fraiseql/fraisier/issues/162)). After every successful deploy the webhook inspects the deployed `pyproject.toml`. If `[project].dependencies` (or any `[project.optional-dependencies.*]` group) contains an exact `fraisier==X.Y.Z` pin newer than the running webhook, fraisier detaches a worker that runs `uv tool install --force --refresh-package fraisier fraisier==X.Y.Z` against the webhook user's own uv tool directory, then asks the systemctl-helper socket to restart the webhook unit. The current deploy is unaffected — the upgrade applies to the next deploy. Range-pinned (`>=`, `~=`, `!=`) and unpinned dependencies are intentionally skipped. Complements the bootstrap-side restart already shipped in [#156](https://github.com/fraiseql/fraisier/issues/156) by covering the deploy-driven path (the operator-driven path was already covered).
- **`fraisier-{project}-webhook.service` in the systemctl-helper allowlist**. The self-upgrade above restarts the webhook via the existing root-privileged `fraisier-systemctl-helper.service` socket — the webhook process is not root, so it cannot `systemctl restart` itself directly. The helper rejects any service not in its compile-time allowlist; the webhook unit is now included by `_collect_allowed_services` in `fraisier/scaffold/renderer.py`.
- **`webhook.self_upgrade` config knob**. Default: `true`. Set `webhook: { self_upgrade: false }` in `fraises.yaml` to opt out per webhook.

### Upgrade notes

- Existing installations must re-scaffold and re-run `install.sh` to add the webhook unit to the systemctl-helper allowlist. Until they do, the install side of the self-upgrade succeeds but the restart RPC is rejected (logged at `error` level, deploy is not affected).
- Self-upgrade logs land in `/var/lib/fraisier/self-upgrade/{project}-{ts}.log` (one file per upgrade attempt). Inspect there when a self-upgrade does not seem to have taken effect.

## [0.17.0] - 2026-05-21

### Added

- **Parallel `pg_dump` via `backup.jobs`** ([#202](https://github.com/fraiseql/fraisier/issues/202)). Set `backup.jobs: N` in `fraises.yaml` or pass `--jobs N` to `fraisier db backup` to run pg_dump with N parallel workers. When `jobs == 1` (default), behaviour is byte-identical to today — a single-stream `pg_dump -Fc` producing one `.dump` file. When `jobs > 1`, fraisier switches to directory format (`pg_dump -Fd -j N`) producing a `<db>_<mode>_<ts>_<algo>.dump/` directory containing `toc.dat` plus per-table `*.dat` blobs. Parallelism comes from concurrent table COPYs.
- **`find_latest_backup` discovers directory-format dumps**. All restore consumers (the CLI restore path, `RestoreMigrateStrategy`) now transparently locate either form. `Path.glob` matched both already; the change is in behaviour lock-in and tests. `pg_restore` auto-detects `-Fd` from the positional directory path, so no caller needed adjusting.
- **`OnFailure=` hook on scaffolded backup units** ([#202](https://github.com/fraiseql/fraisier/issues/202) Phase 4). Closes the alerting gap that hid the original prod incident — when a backup exits non-zero (pg_dump SIGTERM, disk full, TOC verification rejection, size-sanity rejection), systemd now triggers `fraisier-<project>-backup-alert@%n.service`. The default alert is passive — pipes one line through `systemd-cat` into the journal. Operators who want real alerting can override the template with `systemctl edit fraisier-<project>-backup-alert@.service` or replace the file. fraisier ships no notifier choice to avoid lock-in.

### Changed

- **Size sanity check for directory dumps** uses recursive content size, not the directory inode's bare `stat().st_size` (~4096 bytes). Extracted as `_dump_size(path)` in `fraisier/dbops/backup.py`. Without this, a directory dump would falsely trigger the size check whenever a prior file dump existed.
- **`cleanup_old_backups` removes both file and directory dumps** via `shutil.rmtree` for directories, guarded by a resolved-path containment check against `backup_dir` so a glob result cannot escape via a symlinked entry.

### Upgrade notes

- Existing single-file `.dump` backups remain readable; nothing in the v0.16.x line is invalidated.
- Existing installations must re-run `install.sh` to pick up the new `fraisier-<project>-backup-alert@.service` unit and the `OnFailure=` line on the existing backup unit.
- Setting `backup.jobs > 1` requires that the database disk, the backup target disk, and the network between them can sustain N parallel reads/writes; higher `jobs` does not always mean faster. Tune to your hardware.
- The pre-deploy `BackupHook` (the `pg_dump | gzip > *.sql.gz` path in `fraisier/hooks/backup.py`) is intentionally unchanged — that code path is separate from `run_backup()` and does not benefit from parallelism in its current form.

## [0.16.6] - 2026-05-21

### Fixed

- **Scaffolded deploy service unit silently dropped `StrictHostKeyChecking`** ([#152](https://github.com/fraiseql/fraisier/issues/152)). The `Environment="GIT_SSH_COMMAND=ssh -o StrictHostKeyChecking=accept-new"` line was tokenised by systemd before quote handling, so `-o` was rejected with `Invalid environment assignment, ignoring: -o` and the option silently dropped — first-time `git fetch` then failed with SSH exit 255 (the symptom #116 had originally tried to address). The template now uses the equivalent no-space form `-oStrictHostKeyChecking=accept-new`; existing installations need to re-scaffold to pick up the fix.
- **Generated sudoers fragment ended with a double newline** ([#161](https://github.com/fraiseql/fraisier/issues/161)). `pre-commit-hooks/end-of-file-fixer` flagged the file on every commit. The blank-line separator between rules is now suppressed on the final iteration via `{% if not loop.last %}`, preserving readability between rules without trailing whitespace.
- **`fraisier sync` aborted with "nothing to commit" when conflicts auto-resolved back to source HEAD** ([#164](https://github.com/fraiseql/fraisier/issues/164)). The clean-merge path already guarded its pre-merge commit with `git diff --cached --quiet`; the conflict-resolution path did not. When every conflicted file was a fraisier-owned file that resolved to source HEAD (which was already the sync branch's tip), the staged index ended byte-identical to HEAD and `git commit --no-edit` exited non-zero. Both paths now route through a single `_commit_if_staged(message)` helper.

## [0.16.5] - 2026-05-21

### Fixed

- **`RebuildStrategy` / `RestoreMigrateStrategy` fail on re-deploy when template database already exists** ([#200](https://github.com/fraiseql/fraisier/issues/200)). Postgres refuses to drop a database with `datistemplate=true` (even `WITH (FORCE)`), so when `create_template=true` is configured, the drop step silently failed on every re-deploy and the subsequent `create_db` failed with "database already exists" until manual intervention. `drop_db` now accepts `clear_template_flag=True`, which issues `UPDATE pg_database SET datistemplate=false WHERE datname=...` before the drop. Both rebuild and restore-migrate strategies pass this flag when re-creating the template, and now check the drop return code so future failures surface immediately instead of cascading.

### Added

- **Post-dump backup verification** ([#202](https://github.com/fraiseql/fraisier/issues/202)). `run_backup()` now runs two cheap defences after `pg_dump` exits successfully:
  - **TOC integrity check** via `pg_restore --list <path>`. Reads the archive header only — no database connection needed — and rejects the backup if the TOC fails to parse. Catches the truncation pattern seen in the recent prod incident (pg_dump SIGTERMed mid-write, leaving the TOC intact but data blocks truncated).
  - **Size sanity check** vs the most recent same-mode dump in the output directory. A new dump under 50% of the previous one's size is rejected with a `BackupResult` that names the byte counts.
  Both checks shrink the silent-truncation window from "until someone tries to restore" down to "next backup attempt." Implements step 1 of #202; parallel `pg_dump -Fd -j N` support and systemd `OnFailure=` scaffold hooks (steps 2 and 3) follow separately.

## [0.16.4] - 2026-05-19

### Added

- **Template database version stamping** ([#198](https://github.com/fraiseql/fraisier/issues/198)). `RebuildStrategy` now writes a build-time version stamp into the source database's `public.tb_version.app_version` immediately before cloning the template. The atomic `CREATE DATABASE … TEMPLATE …` carries the stamp into the template, so downstream consumers (e.g. a reseed endpoint) can read `tb_version.app_version` from the template and reject reseeds from stale templates.
  - The version is auto-discovered from `<project>/version.json` (preferred) or `<project>/pyproject.toml`. No `fraises.yaml` change is required for standard projects.
  - New optional `database.app_version` key in `fraises.yaml` to override auto-discovery. Invalid values (anything outside `[A-Za-z0-9._+\-]`, including PEP 440 epoch versions like `1!2.3.4`) cause `RebuildStrategy` to fail loudly at construction with a `ValueError` so typos do not silently produce unstamped templates.
  - The stamp is best-effort: if no version is resolvable, if `tb_version` is missing, or if psql returns a non-zero exit, fraisier logs a warning and the rebuild succeeds normally — the protection is fail-safe on the consumer side.
  - **Requires `public.tb_version` to contain at least one row.** The UPDATE has no WHERE clause and would silently affect zero rows on an empty table; fraisier detects this case (`"UPDATE 0"` in psql stdout) and emits a distinct warning ("`tb_version` is empty; template will be unstamped") instead of logging false-positive success. Projects must seed `tb_version` with one row as part of their schema for the stamp to take effect.
  - The race against a reconnecting app overwriting the stamp between commit and clone is closed by a `terminate_backends → stamp → terminate_backends → create_db(template, template=source)` window inside the rebuild's `create_template` block. `CREATE DATABASE … TEMPLATE …` itself fails closed if any backend slipped through.

### Upgrade notes

- Templates created by earlier fraisier versions are not stamped. Consumers that strictly reject unstamped templates will refuse reseeds from these pre-existing templates until the next rebuild. Operators should either trigger a rebuild after upgrade, or implement a grace period in their consumer that treats a missing stamp as "unknown" rather than "stale" during the cutover.

## [0.16.3] - 2026-05-18

### Fixed

- **`gateway.conf` crashes nginx in multi-server setups** ([#197](https://github.com/fraiseql/fraisier/issues/197)). When per-environment nginx configs exist (`gateway_env.conf`), `gateway.conf` no longer emits environment-specific HTTPS `server {}` blocks with SSL certificate paths that may not exist on every machine. It now contains only shared directives (`limit_req_zone`, HTTP catch-all) so it can be safely installed unconditionally on all servers. The legacy single-server path (no per-env nginx) is unchanged.

## [0.16.2] - 2026-05-16

### Added

- **`create_template` support in `RebuildStrategy`**. Set `create_template: true` (and optionally `template_name: <name>`) in fraises.yaml under `database:` to snapshot the freshly-rebuilt database as a PostgreSQL template database after every rebuild. The default template name is `template_<db_name>`. This allows downstream tooling (e.g. a reseed endpoint) to restore from the template using `CREATE DATABASE … TEMPLATE …` for a fast, schema-current reset without re-running the full rebuild.

## [0.16.1] - 2026-05-16

### Fixed

- **`uv sync` fails when root-owned `__pycache__` dirs exist in app venv** ([#196](https://github.com/fraiseql/fraisier/issues/196)). Three-layer fix: (1) `fraisier/__init__.py` now sets `sys.dont_write_bytecode = True` and `PYTHONDONTWRITEBYTECODE=1` at import time to prevent future `__pycache__` creation regardless of invocation context; (2) `install.sh` cleans up existing root-owned `__pycache__` directories in app venvs and the deploy user's tool install dir on every scaffold run; (3) the install helper and deployer now detect the `__pycache__` permission pattern and provide actionable advice in the error message.

## [0.16.0] - 2026-05-11

### Added

- **Parallel `pg_restore` via `restore.jobs`** ([#195](https://github.com/fraiseql/fraisier/issues/195)). Set `restore.jobs: N` in fraises.yaml or pass `--jobs N` on the CLI to run pg_restore with `-j N` for parallel restore. Default is 1 (no change in behavior).

- **Compression preference for backup selection** ([#195](https://github.com/fraiseql/fraisier/issues/195)). Set `restore.preferred_compression: lz4` (or `zstd`, `gzip`) to prefer backups compressed with a faster algorithm. Falls back to the newest backup if no match is found. Also pass `--preferred-compression` on the CLI.

- **Compression algorithm in backup filenames** ([#195](https://github.com/fraiseql/fraisier/issues/195)). `run_backup()` now encodes the compression algorithm in the dump filename (e.g. `mydb_full_20260511_0030_lz4.dump`), enabling compression-aware backup selection.

- **Restore timing observability** ([#195](https://github.com/fraiseql/fraisier/issues/195)). The restore pipeline now tracks per-phase timing (pg_restore, migration, total). Durations are logged, returned in `StrategyResult`, printed by the CLI after restore, and recorded in the `fraisier_restore_duration_seconds` Prometheus histogram.

## [0.15.0] - 2026-05-05

### Added

- **SSH dispatch for `history`, `rollback`, and `stats`** ([#194](https://github.com/fraiseql/fraisier/issues/194)). When an environment is SSH-configured, these commands now fetch data from the remote server's database instead of reading the local (nearly empty) database. The remote invocation is controlled by two new optional SSH config fields: `ssh.db_path` (sets `FRAISIER_DB_PATH` on the remote) and `ssh.fraisier_bin` (path to the remote executable, default `"fraisier"`).
- `stats` command gains `--env/-e` flag to filter by environment and `--json` flag for structured output.
- `webhooks` command prints a `Note: Showing local webhook events only.` notice to set expectations when SSH-configured environments exist.

## [0.14.3] - 2026-05-05

### Security

- **`fraisier-install-helper` accepted arbitrary commands with no allowlist** (adversarial review). Any caller with write access to the Unix socket could invoke any subprocess as the privileged deploy user. Fixed by baking the allowed command into the systemd unit at scaffold render time (`ExecStart=fraisier-install-helper uv sync --frozen`) and enforcing an exact-match check in the handler. Requests with a mismatched command are rejected with a structured error response.

- **Shell injection in `_regenerate_scaffold` and `_install_scaffold`** (adversarial review). Both methods built `sh -c "cd {project_dir} && {fraisier_exe} ..."` using f-strings with unquoted paths. A project directory or executable path containing shell metacharacters would be executed verbatim. Fixed by replacing the shell invocation with `runner.run([...], cwd=str(project_dir))`, eliminating the shell entirely.

- **`_DeliveryDedupe` webhook replay store was not thread-safe** (adversarial review). Concurrent webhook requests could race on `_store` dict mutation, causing missed deduplication or corruption. Fixed by adding a `threading.Lock()` around all read/write access.

### Fixed

- **`is_deployment_locked` had a TOCTOU race** (adversarial review). An `exists()` pre-check before `open()` could return `False` for a directory that was created between the check and the open, or `True` for a file deleted in the same window. Removed the pre-check entirely; `FileNotFoundError` from `open()` is now caught and returns `False`.

- **`mkstemp()` file descriptor leak in `status.py`** (adversarial review). `tempfile.mkstemp()` returns an OS-level fd that must be closed with `os.close()` before `Path.write_text()` opens the same path. Fixed by adding `os.close(_fd)` immediately after `mkstemp()`.

- **Remote tmp dir collision in `_upload_tree_with_password`** (adversarial review). The hardcoded path `/tmp/.fraisier-upload-tree` would be shared by concurrent uploads to the same host. Fixed by appending a 12-character random hex suffix (`uuid4`). Added try/except to clean up the remote dir if the tar step fails.

- **Jinja2 context mutation without cleanup in `_render_scaffold_install_helper`** (adversarial review). A `KeyError` or render failure after `self.context["scaffold_install_script"]` was set left the renderer in dirty state for subsequent calls. Fixed by wrapping the mutation in `try/finally` so the key is always deleted.

- **`systemctl enable --now` does not reload an already-running unit** (adversarial review). `install.sh` used `enable --now`, which starts a stopped unit but does not restart a running one after the unit file changes. Split into `systemctl enable` + `systemctl restart` so re-running install always picks up changes.

- **Starlette `QueryParams` private dict mutated in legacy webhook route** (adversarial review). The `github_webhook` compatibility endpoint set `request._query_params` to a plain `dict`, but Starlette's routing layer expects a `QueryParams` instance. Fixed by assigning `QueryParams("provider=github")`.

- **`_try_scaffold_install_via_socket` swallowed `json.JSONDecodeError` and `UnicodeDecodeError`** (adversarial review). A malformed response from the helper socket would propagate as an unhandled exception rather than triggering the sudo fallback. Added both error types to the `except` clause.

## [0.14.2] - 2026-05-05

### Fixed

- **`fraisier sync` aborts when pre-commit hooks modify auto-resolved files** ([#192](https://github.com/fraiseql/fraisier/issues/192)). The two internal bookkeeping commits made during a sync operation (`Pre-merge <tgt> into sync branch`) were invoked without `--no-verify`, so hooks such as `end-of-file-fixer` or `trailing-whitespace` could modify a resolved file and exit with code 1, causing fraisier to abort and clean up the branch. Fixed by adding `--no-verify` to both commit calls — these commits are fraisier internals, not user code, and must never trigger user-configured hooks.

## [0.14.1] - 2026-05-04

### Fixed

- **`confiture migrate preflight` fails with `FileNotFoundError` when confiture is installed in a venv** ([#190](https://github.com/fraiseql/fraisier/issues/190)). `_run_confiture_preflight` invoked `confiture` as a bare subprocess command, which requires the binary to be on `PATH`. When fraisier and confiture are installed together via `uv sync` (not `uv tool install confiture`), the binary lives in the venv's `bin/` directory rather than on `PATH`. Fixed by resolving the executable relative to `sys.executable` (`Path(sys.executable).parent / "confiture"`), which is always correct regardless of how the venv is activated.

## [0.14.0] - 2026-04-29

### Added

- **Migration preflight for `RestoreMigrateStrategy`** ([#187](https://github.com/fraiseql/fraisier/issues/187), [#188](https://github.com/fraiseql/fraisier/issues/188), [#189](https://github.com/fraiseql/fraisier/issues/189)). Before the expensive `pg_restore`, fraisier now optionally runs all pending migrations against a schema-only copy of the backup — using `confiture migrate preflight --against` (requires fraiseql-confiture ≥ 0.9.4). Each migration executes inside a SAVEPOINT that is always rolled back; the original database is never touched. A structured `MigrationPreflightResult` with per-migration pass/fail details is returned. On failure, a `MigrationPreflightError` (recoverable, code `MIGRATION_PREFLIGHT_FAILED`) is raised before any destructive operation begins.

  Key details:
  - Controlled via `preflight:` block in `fraises.yaml` (`enabled`, `timeout_seconds`); enabled by default for `restore_migrate` strategy.
  - `RestoreMigrateStrategy.execute()` gains a `skip_preflight=True` escape hatch.
  - New CLI command `fraisier db preflight <fraise> -e <env>` runs the check standalone with text or JSON output.
  - `PreflightConfig` replaces the old `preflight_enabled: bool` field on `RestoreConfig`.
  - Bumped `fraiseql-confiture` dependency to `>=0.9.4` to pick up `--against` support.

## [0.13.3] - 2026-04-29

### Fixed

- **Restore strategy fails when deploy user has no matching PostgreSQL database** ([#185](https://github.com/fraiseql/fraisier/issues/185)). `_pg_cmd` silently dropped the database path from `connection_url`, so `terminate_backends`, `drop_db`, `check_db_exists`, `create_db`, and `prune_templates` connected to a database named after the unix user instead of the maintenance database. Fixed by extracting the URL's database path and injecting `-d` (for psql/pg_restore) or `--maintenance-db` (for createdb/dropdb) when the caller hasn't already specified one. `admin_url` must now include an explicit maintenance database path (e.g. `/postgres`).

- **Resolved all `ty` type-checking errors** across `bootstrap_freebsd.py`, `service_managers/systemd.py`, and several test files.

## [0.13.2] - 2026-04-27

### Fixed

- **`trigger-deploy` path fails: `sudo -u <app_user> uv sync` cannot find `uv`** ([#184](https://github.com/evoludigit/fraisier/issues/184)). When the socket-activated install helper is unavailable, the fallback `sudo -u` path ran the install command with a bare binary name (e.g. `uv`). Since `sudo` resets `PATH`, per-user installations of `uv` (e.g. `~/.local/bin/uv`) were not found. Fixed by resolving the binary to an absolute path via `shutil.which()` before constructing the `sudo` command. Falls back gracefully to the bare name if resolution fails.

## [0.13.1] - 2026-04-27

### Fixed

- **`is_active()` crashes when service is already stopped (exit code 3)** ([#183](https://github.com/fraiseql/fraisier/issues/183)). `_call_via_socket()` raised `CalledProcessError` for any non-zero exit code, but `systemctl is-active` returns exit code 3 for inactive services. The `check` parameter was not forwarded to the socket path, so `status()` (which passes `check=False`) still crashed. Fixed by adding a `check` parameter to `_call_via_socket()` and forwarding it from `_run_systemctl()`. This unblocks all automated restore-migrate deployments when the target service happens to be stopped.

## [0.11.1] - 2026-04-21

### Fixed

- **Nginx config not regenerated when `fraises.yaml` scaffold configuration changed** ([#176](https://github.com/evoludigit/fraisier/issues/176)). The `ConfigWatcher.save_hash()` method was never called after scaffold regeneration, so the `.config_hash` file was never written. This caused either unnecessary regeneration on every deployment, or (if the hash file existed from a previous operation) changes were never detected. Additionally, scaffold install failures were silently logged as warnings, leaving nginx unreloaded with no visible indication of failure. Fixed by:
  - Calling `save_hash()` after successful scaffold regeneration + install to persist state across deployments
  - Upgrading error logging from `logger.warning` to `logger.error` with helpful hints for manual recovery
  - Removing `# pragma: no cover` annotations from scaffold methods so they're properly tested

## [0.11.0] - 2026-04-20

### Added

- **`--prefer-source` flag for `fraisier sync` command** — auto-resolves sync conflicts by preferring the source (upstream/target-branch) when the current branch is behind. Useful for unattended sync workflows where local changes should be discarded in favor of the upstream version.

## [0.10.0] - 2026-04-18

### Added

- **`fraisier db exec` — run read-only SQL on any fraise, locally or over SSH.** New CLI command and supporting `fraisier.dbops.exec` module providing:
  - `is_readonly_sql()` — strips leading comments and validates the first keyword against a safe allowlist (`SELECT`, `EXPLAIN`, `SHOW`, `WITH`, `TABLE`). Rejects all DDL/DML (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `CREATE`).
  - `build_psql_argv()` — constructs a `psql --no-psqlrc` invocation with `SET statement_timeout` injected, supporting `table` (default), `--csv`, and `--json` output formats.
  - Runs locally via `subprocess.run` when no `ssh` block is configured, or tunnels through `fraisier.ssh.short_cmd` when an SSH target is present — same code path, zero duplication.
  - Production safety gate: prompts for confirmation when `--env production` is passed.
  - `--timeout` (default 30 s) with validation (must be > 0).
  - `--file` flag to read SQL from a file; mutually exclusive with the inline SQL argument.
  - Accepts a plain database name or a full `postgresql://` URL from `database.admin_url`.

## [0.8.5] - 2026-04-17

### Fixed
- **`uv tool install --force` fails with Permission denied on __pycache__ in tool environment** (#167). Python creates root-owned `__pycache__/` directories inside the deploy user's tool installation when the systemctl helper runs as root, causing reinstalls to fail. Four service templates (deploy-service.j2, fraisier-webhook.service.j2, poll-deploy.service.j2, restore-staging.service.j2) now set `PYTHONDONTWRITEBYTECODE=1`, consistent with the existing fix in systemctl-helper.service.j2 and install-helper.service.j2.

## [0.8.4] - 2026-04-17

### Fixed
- **Restore strategy fails with "database already exists" on re-deploy** ([#166](https://github.com/evoludigit/fraisier/issues/166)). The `drop_db` return code was silently ignored: if `dropdb` failed (e.g. a connection reconnected in the window between `pg_terminate_backend` and the drop), execution continued to `createdb`, which then failed with a confusing "already exists" error. The return code is now checked and raises `DatabaseError` immediately. `dropdb` also uses `--if-exists` so a first deploy (database absent) is handled cleanly.

## [0.8.3] - 2026-04-14

### Fixed
- **Zombie uvicorn workers surviving service restart** ([#165](https://github.com/evoludigit/fraisier/issues/165)). Generated systemd units now include `KillMode=control-group` and `TimeoutStopSec=10`, ensuring all worker processes are terminated on stop within a bounded window. Previously, orphaned workers could hold the listening port and cause `Address already in use` crash loops on fast restarts.
- **Default `service.type` changed from `notify` to `exec`.** uvicorn does not implement `sd_notify`, so `Type=notify` confused systemd's lifecycle tracking during stop. `Type=exec` reflects actual server behavior. Existing configs that explicitly set `service.type` are unaffected; configs relying on the default will now get `Type=exec`.

## [0.8.2] - 2026-04-11

### Fixed
- `install-helper` systemd template now allows `AF_INET`/`AF_INET6` so `uv sync` can reach PyPI when the local cache is cold.

## [0.8.1] - 2026-04-11

### Security
- SQL identifier validation in `strategies._provision_roles` — role and database names are now validated against an allowlist before being interpolated into SQL.
- Webhook replay protection via `X-GitHub-Delivery` deduplication — duplicate delivery IDs within a sliding window are rejected.

### Improved
- Replaced 10 unnamed `except Exception:` clauses with named, narrowed handlers across CLI, config, and strategies modules.
- Health check failures now include the check name in log output for easier diagnosis.
- Type annotations in refactored modules (`cli/`, `config/`, `strategies/`) and `webhook.py` — `Any` usage reduced from 52 to ≤20 files.

### Refactored
- `cli/main.py`, `strategies.py`, and `config/loader.py` split into focused sub-modules.
- Timeout constants centralized in `fraisier/constants.py`.

### Tests
- Coverage extended to the CLI module; unjustified `# pragma: no cover` markers removed.

### Known follow-up
- ~100 `except Exception as e:` broad handlers across `strategies/`, `providers/`, `deployers/`, and `health_check.py` still need a focused audit. Deferred to a future remediation round.

## [0.8.0] - 2026-04-11

### Changed — Breaking

- **Privilege model collapsed to `admin_url` only.** Strategies that perform privileged database operations (`rebuild`, `restore_migrate`) now require a superuser connection string in `database.admin_url`. Fraisier no longer falls back to `sudo -u postgres`, generates a `pg-wrapper.sh` script, emits a `(postgres) NOPASSWD:` sudoers rule, or injects `FRAISIER_PG_WRAPPER` into the generated systemd units. The runtime probes that previously tried to detect a broken sudo+`NoNewPrivileges=true` combination are gone — there is no sudo path left to probe. `validate-deployment` / `validate-remote` check only the systemctl wrapper. `fraisier test-wrapper` only accepts `systemctl` as its wrapper type.

  **Migration.** Set `database.admin_url` on every environment using `rebuild` or `restore_migrate`. The recommended form is peer-auth over the Unix socket:

  ```yaml
  database:
    strategy: rebuild
    admin_url: "postgresql:///postgres?host=/var/run/postgresql"
  ```

  Or via environment variable:

  ```yaml
  database:
    strategy: rebuild
    admin_url: "${PG_ADMIN_URL}"
  ```

  **Backups are unaffected.** Backups now run `pg_dump` against the fraise's own `database_url` instead of `sudo -u postgres`. `pg_dump` only needs SELECT on the app's own tables, which `database_url` already provides. No action required if `database_url` is already set — and it is, for every fraise with a database.

  **Post-upgrade cleanup.** After re-running `fraisier scaffold` and `fraisier scaffold-install`, the `pg-wrapper` script and its sudoers rule are no longer generated, but the old files remain on disk. Remove them to close the residual privilege:

  ```bash
  sudo rm -f /usr/local/libexec/fraisier/pgadmin-<project>
  sudo rm -f /etc/sudoers.d/<project>-pg-wrapper
  ```

  (Substitute `<project>` with your scaffold `project_name`.)

### Fixed

- **Unified SSH invocation path.** `runners.py` SSH commands now include the same `ConnectTimeout` and `BatchMode` defaults as `fraisier logs`, fixing a latent hang on IPv6-only networks. All subprocess-based SSH calls now route through `fraisier.ssh`, which applies the full defensive flag set (`BatchMode=yes`, `ConnectTimeout=30`, `StrictHostKeyChecking=accept-new`, `-n` where appropriate) by construction.

---

## [0.7.12] - 2026-04-10

### Fixed

- **Issue #156: bootstrap restarts the webhook service after a fraisier self-upgrade** — `fraisier bootstrap` now runs a `systemctl restart fraisier-{project}-webhook.service` step immediately after upgrading fraisier, so the new binary takes effect without manual intervention. If the service is not yet running (fresh install), the step is a no-op.

---

## [0.7.11] - 2026-04-10

### Fixed

- **Issue #153: deploy daemon no longer errors on config sync when `/opt/fraisier/` is absent** — `_sync_fraises_yaml` now runs `mkdir -p` on the destination directory before `cp`, so the first deployment on a freshly bootstrapped server succeeds silently instead of logging a recurring "Config sync failed" warning.

---

## [0.7.5] - 2026-04-10

### Fixed

- **`fraisier logs` works correctly from background processes and scripts** — Replaced `os.execvp` with `subprocess.Popen` (inherited stdin/stdout/stderr). TTY behaviour is identical for interactive use (colours, terminal size, Ctrl-C), but the Python process now stays alive so background runners and scripts can track the PID properly.
- **`fraisier trigger-deploy --follow` was silently broken** — The `--follow` path imported `_resolve_deploy_unit_pattern` by its old name after the #154 refactor, causing a silent `ImportError` and never exec-ing into journalctl. Fixed by reusing the `socket_stem` already computed just above the call site.

---

## [0.7.4] - 2026-04-10

### Added

- **Issue #154: `fraisier logs` fetches logs from remote servers** — `fraisier logs <fraise> <env>` now detects whether the target environment is remote (has an `ssh:` block in its config) and SSHs to the target server to run `journalctl` there instead of querying the local machine. `os.execvp` is used so the TTY is inherited and `--follow` / Ctrl-C work correctly over SSH. A new `--service [app|deploy]` option (default: `deploy`) lets operators switch between the deploy-daemon template instances and the main app service. Unit pattern generation now uses the same naming logic as the scaffold (`deploy_socket_name` / `app_service_name`), so patterns always match installed units. `app_service_name()` is extracted to `fraisier.naming` as the single source of truth; the scaffold renderer delegates to it. The `ssh:` block is now validated by the config loader (`host` required, typed fields enforced).

---

## [0.7.3] - 2026-04-10

### Fixed

- **Issue #151: `fraisier sync` auto-resolves file deletions from the source branch** — When the source branch has deleted a file that still exists in the target branch, the sync now detects the deletion (via `git cat-file -e origin/{source}:{file}`) and accepts it with `git rm`, instead of halting with an unresolved conflict error. A log line is printed for each auto-resolved deletion. Conflicts where both sides modified the same file are still surfaced to the user.

---

## [0.7.2] - 2026-04-09

### Fixed

- **Issue #149: stale deploy socket/service files not cleaned up on re-scaffold** — `ScaffoldRenderer` now removes `fraisier-*.socket` and `fraisier-*@.service` files from the `systemd/` output directory that are no longer part of the current render set (e.g. after a fraise rename or the 0.7.1 socket naming change).
- **Issue #150: install.sh migrates pre-0.7.1 generic deploy socket units** — `install.sh` now detects and removes stale `fraisier-{env}.socket` / `fraisier-{env}@.service` / `fraisier-{env}.service` units left by older scaffold versions before installing the new fraise-specific units, preventing duplicate or conflicting unit names on the server.

---

## [0.7.1] - 2026-04-09

### Fixed

- **Issue: deploy socket name collision with multiple fraises** — `deploy_socket_name()` now includes the fraise name in the default unit name: `fraisier-{fraise_name}-{env_key}.socket`. Previously, multiple fraises sharing the same env key (e.g. `production`) generated the same socket unit name, causing last-write-wins overwrites. Resolution order: `systemd_deploy_socket` override → `fraisier-{env.name}.socket` (if `env.name` set) → `fraisier-{fraise}-{env}.socket` (new default) → `fraisier-{env}.socket` (legacy fallback).

---

## [0.7.0] - 2026-04-09

### Added

- **`fraisier sync` CLI command (#140)** — Replaces the `sync.sh` scaffold template. `fraisier sync [pair]` fetches the source branch, detects drift, creates a squash sync branch, auto-resolves fraisier-owned files on merge conflict, and opens a PR with auto-merge enabled. Supports `--list`, `--check` (drift detection only), `--dry-run`, and `--yes` flags.

### Fixed

- **Issue #148: nginx configs always generated for all servers** — `fraisier scaffold` (with or without `--server`) now generates per-environment nginx configs for every server, not just the local one. `scripts/generated/nginx/` is always a complete, committable artifact; each server's `install.sh` uses `_env_active()` to install only its own configs.
- **Issue #147: CORS wildcard regex anchored and dot-escaped** — Wildcard patterns (e.g. `https://*.example.com`) now produce correctly anchored nginx regexes: dots in the domain are escaped before `*` is expanded, and `^`/`$` anchors are added.
- **Issue #145: legacy rate_limit.conf removed before nginx reload** — `install.sh` now deletes `/etc/nginx/conf.d/rate_limit.conf` before reloading nginx when `gateway.conf` owns `limit_req_zone`, preventing duplicate-directive errors on servers upgraded from older fraisier versions.
- **Issue #144: install.sh SCAFFOLD_DIR always derived from script location** — The `SCAFFOLD_DIR` default no longer depends on the `STANDALONE` flag; it is always inferred from the script's own path, fixing silent no-ops when run outside the standard directory.

### Removed

- **`sync.sh.j2` scaffold template** — Replaced by the `fraisier sync` CLI command. Projects that referenced a generated `sync.sh` should switch to `fraisier sync`.

---

## [0.6.0] - 2026-04-08

### Breaking Changes

- **CORS origins configuration format changed** — `cors_origins` now requires structured objects. Plain strings are no longer accepted. Update `["https://*.example.com", "https://api.example.com"]` to `[{"pattern": "https://*.example.com", "type": "wildcard"}, {"pattern": "https://api.example.com", "type": "literal"}]`.

### Added

- **Structured CORS origins with explicit types** — `cors_origins` entries now support:
  - `"type": "literal"` — Escapes dots for nginx regex (e.g., `https://api.example.com` → `~https://api\.example\.com`)
  - `"type": "wildcard"` — Converts `*` to subdomain regex (e.g., `*.example.com` → `~https://[a-zA-Z0-9-]+\.example\.com`)
  - `"type": "regex"` — Raw nginx regex without processing (e.g., `^https://.*\.custom\.com$`)
- **Conditional WatchdogSec support** — `service.watchdog_sec` field enables `WatchdogSec` in systemd service units for servers that support `sd_notify` (e.g., gunicorn). Defaults to disabled for uvicorn compatibility.
- **Server type configuration** — `service.server_type` field (`"uvicorn"` or `"gunicorn"`) for future server-specific optimizations.

- **Socket-based install helper (#124)** — New `fraisier-install-helper` daemon (socket + service systemd units) runs as `install_user`, accepts install commands over a Unix socket owned by `deploy_user`. Eliminates the `sudo -u` dependency at deploy time. `fraisier-webhook` emits `FRAISIER_INSTALL_SOCKET_*` env vars; `install.sh` installs and enables the units automatically.
- **Scaffold sync promotion scripts (#139)** — New `sync.sh` scaffold template generates a git-based promotion script per `scaffold.sync` pair defined in `fraises.yaml`. The script fetches, detects drift, creates a sync branch, pre-merges the target, auto-resolves fraisier-owned files, and opens a PR via `gh`.
- **Stale service file warning at deploy time (#142)** — `fraisier deploy` now warns when the live systemd service file differs from what fraisier would generate, prompting a `fraisier scaffold` run before the next deploy.

### Fixed

- **Issue #138: nginx CORS map supports wildcard subdomain patterns** — Wildcard patterns like `https://*.example.com` now generate proper nginx regex patterns.
- **Issue #137: WatchdogSec properly omitted for non-sd_notify servers** — WatchdogSec is now conditionally included only when configured, preventing uvicorn services from being killed every 60 seconds.
- **Issue #127: gateway.conf spurious SSL catch-all block suppressed** — `server_name` is now aggregated across per-environment nginx blocks when not set at the fraise level, so `has_server_names` is correctly `True` and the `server_name _` SSL catch-all is omitted.

---

## [0.5.28] - 2026-04-07

### Added

- **`fraisier health --width` option** — Table now expands to terminal width by default (`os.get_terminal_size()`), eliminating column truncation. Pass `--width N` to override. Falls back to 120 when terminal size is unavailable (e.g. CI/piped output).

## [0.5.27] - 2026-04-07

### Added

- **Custom per-environment health endpoints with headers and field mappings (#136)** — `fraisier health` now uses the full `health_check.url` from each environment config as-is (no path stripping). Optional `health_check.headers` dict allows authenticated endpoints. Optional per-environment `version_field` and `migration_field` override the global defaults with dot-notation path support (e.g. `versions.app`). Falls back to global `health.version_field` / `health.migration_field` when not set per-environment.

### Fixed

- **pytest-asyncio missing from dev dependency group** — `pytest-asyncio` was declared in `[project.optional-dependencies]` but not in `[dependency-groups]`, causing async tests to fail silently after `uv sync`.

## [0.5.25] - 2026-04-07

### Fixed

- **fraisier health only shows last environment when multiple environments share the same fraise name (#130)** — The services dict used `fraise_name` as key, causing overwrites for each environment iteration. Changed to use composite key `f"{fraise_name}-{env_name}"` so all environments appear in the health table.

- **fraisier health URL column strips scheme for remote services (#131)** — The URL display logic incorrectly split on `:` and took the last part, dropping `https://` for remote URLs. Now displays the full base URL.

- **fraisier health table lacks Environment column (#132)** — The table merged fraise name and environment into a single Service column. Added a dedicated Environment column for clarity, with Service showing only the fraise name.

- **fraisier health does not display migration number** — Added support for parsing and displaying migration information from health endpoint responses. Added `include_migration` config option and Migration column in health table.

## [0.5.24] - 2026-04-07

### Added

- **`fraisier db restore` command (#129)** — Expose the staging restore workflow
  (pg_restore → rollback template → migrate → validate) as a user-facing command. The
  nightly `restore-staging-from-production-backup.service` systemd unit previously called
  a broken `trigger-deploy` path and did nothing useful; it now calls
  `fraisier db restore api staging` and works correctly. Supports `--from-backup` to restore
  from a specific dump file (useful for testing), `--dry-run` to preview the plan, and
  `--no-service-restart` to skip service management if needed.

- **Scaffold templates for staging restore** — Generated `restore-staging.service` and
  `restore-staging.timer` systemd units for nightly restores. Auto-discovers fraises with
  `restore_migrate` strategy and generates correct `fraisier db restore` commands.
  When running `fraisier scaffold-install --apply` on existing servers, the broken service
  unit is automatically replaced with the corrected one.
  Conditionally rendered only when `restore_migrate` is configured to avoid invalid
  systemd units in configs without staging restore.

- **CLI consistency** — All fraise database commands now use positional `ENVIRONMENT`
  arguments instead of flags (e.g., `fraisier db restore api staging` instead of
  `fraisier db restore api -e staging`), matching the pattern of `trigger-deploy`, `logs`,
  and other top-level commands.

### Fixed

- **Server-scoped scaffold collectors** — `pg_allowed_databases`, `allowed_services`, and
  `has_database` now use server-filtered fraises (`local_fraises`) instead of the unfiltered
  global list. Previously, rendering with `--server` included databases and services from
  all servers, causing cross-server leakage in generated pg-wrapper and systemctl-wrapper
  allowlists.

- **ReadWritePaths use configured `app_path`** — `restore-staging.service` and
  `poll-deploy.service` templates now derive `ReadWritePaths` from the actual `app_path`
  in environment config instead of hardcoded `/opt/<fraise_name>`. restore-staging further
  restricts paths to environments with `restore_migrate` strategy.

- **Socket-based systemctl for restore and poll-deploy** — `restore-staging.service` and
  `poll-deploy.service` now use `FRAISIER_SYSTEMCTL_SOCKET` (the socket-activated helper
  running as root) instead of the legacy `FRAISIER_SYSTEMCTL_WRAPPER` which lacked
  privilege escalation inside systemd's security namespace.

- **CWD-independent `db restore` migrations** — Relative `confiture_config` paths (default:
  `confiture.yaml`) are now resolved against `app_path` before being passed to confiture.
  Previously, migrations failed when the service's working directory was not the app
  directory, because confiture could not find `db/environments/<env>.yaml` relative to CWD.

- **Deduplicate ReadWritePaths in service templates** — `poll-deploy.service` and
  `restore-staging.service` now emit each `app_path` once even when multiple fraises
  share the same path on a server.

- **Deduplicate sudoers pg-wrapper rules** — The sudoers fragment now emits each
  `(user, pg-wrapper)` rule once regardless of how many environments use admin
  strategies. Also scoped to `local_fraises` to avoid cross-server leakage.

---

## [0.5.17] - 2026-04-06

### Fixed

- **Multi-server `install.sh` silent overwrites (#125)** — Running `fraisier scaffold --server A`
  then `--server B` silently overwrote `install.sh` with B's config, corrupting deployments on
  server A. The problem occurred because `install.sh` was rendered per-server at scaffold time,
  and successive runs overwrote the same output file. Fixed by adding runtime server detection:
  `install.sh` now detects the current machine's hostname at startup and conditionally installs
  only the units relevant to that machine. Requires new `servers:` section in `fraises.yaml`
  mapping logical server hostnames to machine hostnames (e.g., `prod.example.com` → 
  `[backend-prod-01, backend-prod-02]`). Single `install.sh` now works across the entire cluster
  with zero ambiguity.

---

## [0.5.16] - 2026-04-06

### Fixed

- **`poll-deploy.service.j2` deploys wrong fraise on wrong environment** — The service
  hardcoded `{{ fraise_names | first }} production`, so only the first fraise was polled and
  the environment was always `production` regardless of which server the unit ran on. The
  service now loops over `local_fraises` (server-filtered) and generates one `ExecStart`
  line per (fraise, environment) pair. The binary path was also wrong (`/usr/local/bin/fraisier`
  instead of the deploy user's uv-tool path) and is now consistent with all other templates.

- **`ScaffoldConfig` missing `socket_user`/`socket_group` fields** — The deploy-socket
  template referenced `scaffold.socket_user` and `scaffold.socket_group` via Jinja
  `|default('www-data')` filters, making them silently unconfigurable. Both fields are now
  declared in `ScaffoldConfig` with `"www-data"` as the default.

- **Bootstrap uploads scaffold without checking for placeholder files** — When a template
  file is missing from the package, `ScaffoldRenderer` writes a `# Placeholder:` stub. The
  bootstrap step now inspects each rendered file and fails early with a clear error rather
  than uploading broken stubs that produce confusing failures on the remote server.

- **Config module refactor lint cleanup** — The `config/` package re-export module had
  stale unused imports (`_config`, `_config_lock` without `noqa`), an unsorted `__all__`,
  and test files had `noqa` directives that were no longer needed after adding `F401` to the
  test ignore list. All cleaned up.

---

## [0.5.15] - 2026-04-06

### Fixed

- **Watchdog kills uvicorn-based services every 60 seconds** — `service.j2` unconditionally
  added `WatchdogSec=60` but uvicorn does not implement `sd_notify` keepalive pings, so
  systemd would kill every instance exactly 60 seconds after startup. Removed `WatchdogSec`
  from the template (the fraisier-webhook template already omitted it with an explanatory
  comment for the same reason).

---

## [0.5.14] - 2026-04-06

### Fixed

- **Bootstrap installs stale fraisier version due to uv index metadata cache** — `uv tool install
  --force` reinstalls but uses cached PyPI index metadata, so newly published versions are invisible
  until the cache expires. Added `--refresh-package fraisier` to the bootstrap install command so
  the index is always refreshed when bootstrapping, ensuring the server receives the exact client
  version.

---

## [0.5.13] - 2026-04-06

### Fixed

- **`uv tool install --force` fails with "Permission denied" on reinstall** — the systemctl
  helper service runs as root and causes Python to create root-owned `__pycache__/`
  directories inside the deploy user's fraisier tool installation. When uv later tries to
  force-reinstall fraisier it cannot remove those root-owned directories. Added
  `Environment=PYTHONDONTWRITEBYTECODE=1` to the helper service so Python never writes
  bytecode cache files, keeping the tool directory entirely owned by the deploy user.

---

## [0.5.12] - 2026-04-06

### Fixed

- **`/run/fraisier/` still root-owned: `systemctl-helper.socket` had `RuntimeDirectory=fraisier`** —
  the socket unit (which runs as root via `SocketUser=root`) also declared `RuntimeDirectory=fraisier`
  with `RuntimeDirectoryMode=0755`. On every socket start/restart, systemd recreated `/run/fraisier/`
  owned by root, overwriting the `acme_deploy`-owned directory managed by the webhook service.
  Removed `RuntimeDirectory` and `RuntimeDirectoryMode` from the socket unit; `/run/fraisier/` is
  now managed exclusively by the webhook service.

---

## [0.5.11] - 2026-04-06

### Fixed

- **`/run/fraisier/` still wiped during v0.5.7 → v0.5.10 upgrade** — the previous fix
  stopped the helper service *before* daemon-reload, which meant systemd used the OLD
  unit (which had `RuntimeDirectory=fraisier`) for the stop phase and still wiped the
  directory. The correct approach is to copy the new unit files, run `daemon-reload`
  first (so systemd loads the new unit without `RuntimeDirectory`), and *then* restart
  the service — the stop phase now uses the new unit and `/run/fraisier/` is preserved.

---

## [0.5.10] - 2026-04-06

### Fixed

- **`/run/fraisier/` wiped during upgrade from v0.5.7 → v0.5.9** — `install.sh` now
  explicitly stops the old helper service and socket *before* copying the new unit files
  and running `daemon-reload`. This prevents the old helper service (which had
  `RuntimeDirectory=fraisier`) from wiping `/run/fraisier/` at daemon-reload time. After
  the new files are in place, deploy sockets are restarted to ensure their socket files
  exist, then the helper socket is started.

---

## [0.5.9] - 2026-04-06

### Fixed

- **Every deployment wiped `/run/fraisier/` and destroyed all socket files** — the
  `systemctl-helper.service` template included `RuntimeDirectory=fraisier` (and
  `RuntimeDirectoryMode=0755`). Since the helper runs as root, systemd recreated
  `/run/fraisier/` as a root-owned directory on every activation, wiping the deploy
  socket files and the helper socket file itself. Removed `RuntimeDirectory` from the
  helper service; `/run/fraisier/` is now managed exclusively by the webhook service
  (which uses `RuntimeDirectoryPreserve=restart`).

---

## [0.5.8] - 2026-04-06

### Fixed

- **systemctl helper socket file missing after webhook restart** — `install.sh` installed the
  helper service and socket unit files but never restarted the socket, so the socket file in
  `/run/fraisier/` was never (re)created. Added `systemctl restart fraisier-{project}-systemctl-helper.socket`
  after the install step, mirroring the pattern used for deploy socket units.

---

## [0.5.7] - 2026-04-06

### Fixed

- **Duplicate `ReadWritePaths` in generated deploy service units** — the `deploy-service.j2`
  template had hardcoded `ReadWritePaths=/run/fraisier` and `ReadWritePaths={{ scaffold.config_dir }}`
  entries below the manifest loop. After the v0.5.6 fix those same paths are now emitted by the
  manifest loop, producing duplicates. The hardcoded lines have been removed; the manifest is now
  the sole source of all `ReadWritePaths` entries.

---

## [0.5.6] - 2026-04-06

### Fixed

- **Deploy service missing `ReadWritePaths` for `/opt/fraisier`, `/var/lib/fraisier`, `/run/fraisier`** —
  `build_manifest()` was collecting deploy socket stems *after* building the global paths, so the deploy
  service unit stems were absent from `read_write_units` on the three shared fraisier directories.
  Stems are now collected first and included in `shared_rw_units` used by all global paths.
- **`GIT_SSH_COMMAND` env assignment ignored by systemd** — the unquoted value
  `Environment=GIT_SSH_COMMAND=ssh -o StrictHostKeyChecking=accept-new` caused systemd to log
  `Invalid environment assignment, ignoring: -o` (spaces split the value into separate tokens).
  Fixed to `Environment="GIT_SSH_COMMAND=ssh -o StrictHostKeyChecking=accept-new"`.

---

## [0.5.5] - 2026-04-06

### Fixed

- **Deploy socket files not recreated after first-time webhook install** — `install.sh` now
  restarts all local deploy socket units after the webhook service restart, ensuring their
  socket files are always present in `/run/fraisier/` for `validate-setup` to find.

---

## [0.5.4] - 2026-04-06

### Fixed

- **Deploy socket files wiped on webhook restart** — the webhook service's `RuntimeDirectory=fraisier`
  caused systemd to remove and recreate `/run/fraisier/` on service restart, destroying socket
  files created by co-located deploy socket units. Added `RuntimeDirectoryPreserve=restart` so
  `/run/fraisier/` and its contents survive webhook restarts (still cleaned on full stop/reboot).

---

## [0.5.3] - 2026-04-06

### Fixed

- **Webhook service unit not installed by `install.sh`** — `install.sh` installed the
  systemctl helper, sudoers, app units, and deploy socket units, but never the
  `fraisier-{project}-webhook.service` file itself. Upgrades to webhook configuration
  (e.g. `FRAISIER_SYSTEMCTL_SOCKET`, `NoNewPrivileges`, `ReadWritePaths`) were silently
  not applied on re-bootstrap. Now copies the webhook service file and restarts it.
- **`fraisier-{project}-webhook.service` added to `get_install_mapping()`** so
  `scaffold-diff` correctly detects divergence between generated and installed webhook units.

---

## [0.5.2] - 2026-04-06

### Fixed

- **sudoers install rule not generated when `install.user` is defined at fraise level** —
  `_collect_deduplicated_sudoers_rules` only checked `env_config` for the `install` key,
  missing the common pattern where `install` is declared once at the fraise level and
  inherited by all environments. Now falls back to fraise-level install config.

---

## [0.5.1] - 2026-04-06

### Breaking Changes

- Scaffold output changed: regenerate and reinstall all systemd service units after upgrading.
  Generated webhook and deploy-daemon services now use `FRAISIER_SYSTEMCTL_SOCKET` instead
  of `FRAISIER_SYSTEMCTL_WRAPPER`. The generated sudoers fragment no longer contains
  a systemctl-wrapper NOPASSWD entry.

### Added

- **`fraisier-systemctl-helper`** — root-privileged Unix socket helper for service management.
  Replaces the sudo/wrapper mechanism entirely. Runs as root under systemd socket activation,
  validates commands against an allowlist baked into `ExecStart` args, calls `systemctl`
  directly. `NoNewPrivileges=true` on all services including the helper itself.
- New scaffold templates: `systemctl-helper.service.j2`, `systemctl-helper.socket.j2`.
  Generated as `fraisier-{project}-systemctl-helper.{service,socket}`, installed to
  `/etc/systemd/system/` by `install.sh`, socket enabled on first install.
- `FRAISIER_SYSTEMCTL_SOCKET` environment variable in webhook and deploy-daemon service units —
  points to `/run/fraisier/systemctl-{project}.sock`.
- `resolver.py`: new `systemctl_socket` property.

### Fixed

- **#123: `NoNewPrivileges=true` blocked sudo in webhook service** — sudo is no longer used
  for service management; all services keep `NoNewPrivileges=true`.
- **#122: wrapper called without sudo** — the wrapper mechanism is superseded; the new helper
  requires no sudo at all.

### Removed

- systemctl NOPASSWD block from generated `sudoers` fragment (no longer needed).

---

## [0.5.0] - 2026-04-06

### Breaking Changes

- Scaffold output changed: regenerate and reinstall `install.sh` and all systemd service
  units after upgrading. Generated files are now derived from the path ownership manifest
  rather than per-concern template logic.

### Added

- **PathManifest** — declarative, typed registry of every filesystem path fraisier manages,
  with ownership, permissions, and systemd unit bindings. Replaces scattered path logic.
- **ConfigResolver** — single source of truth for environment variable overrides;
  replaces scattered `os.getenv` calls across the codebase.
- `validate-remote` path checks are now manifest-driven; new managed paths get validation
  and repair automatically without handwritten checkers.

### Fixed

- **#121: `.venv` owned by the wrong user** — now deleted and recreated by the install step
  instead of failing with a non-root `chown` error.
- **ReadWritePaths in generated service units** — now complete and derived from the manifest;
  no more per-bug additions.

### Removed

- Runtime `chown` call in `_install_dependencies` (replaced by manifest-driven delete-and-recreate).
- Hardcoded path-ownership checks in `remote_validator.py` (replaced by manifest loop).
- Scattered `os.getenv` calls outside `resolver.py` and `_env.py`.

---

## [0.4.18] - 2026-04-05

### Fixed
- **Cryptic permission error when `deploy-daemon` runs as wrong user** (#67) — instead of a
  bare `PermissionError` on the lock file, fraisier now checks the current user against the
  configured `deploy_user` before acquiring the lock and emits a clear error with a suggested
  `sudo -u <deploy_user>` command.

---

## [0.4.17] - 2026-04-05

### Fixed
- **Per-env nginx configs had wrong filename and were not installed** (#110) — files were named
  `{project}_{fraise}_{env}.conf` instead of `{server_name}.conf`, mismatching nginx conventions.
  The renderer now uses `nginx_config.server_name` as the filename stem. The generated `install.sh`
  now also copies and symlinks each per-env config into `/etc/nginx/sites-available/` and
  `/etc/nginx/sites-enabled/`, then reloads nginx — previously only `gateway.conf` was installed.

---

## [0.4.14] - 2026-04-04

### Fixed
- **Bootstrap double-sudo fails silently for steps 4 and 10** (#104) — when using `--sudo`
  with a non-root SSH user, the outer `sudo -S` consumed the password from stdin, leaving the
  inner `sudo -u <deploy_user>` with no stdin to read from. Steps 3, 4, and 10 now use
  `sudo -n -u` (non-interactive), which prevents any stdin read since root needs no password
  to switch users.
- **Bootstrap step 4 installs wrong fraisier version on server** (#103) — `_install_fraisier`
  read the version from the hardcoded `__init__.__version__` string, which could be stale
  relative to `pyproject.toml`. It now uses `importlib.metadata.version("fraisier")`, which
  always reflects the actually-installed package version.

---

## [0.4.13] - 2026-04-04

### Fixed
- **`validate-setup` and `deploy` used old socket path pattern** — both commands were
  building the socket directory as `/run/fraisier/{project_name}-{environment}` instead of
  using `deploy_socket_name()`, causing them to look in the wrong place after the naming
  overhaul in v0.4.9.
- **`_check_systemd_units` used a completely wrong unit name** — it was constructing
  `fraisier-{project}-{environment}-deploy.socket`, a pattern that never existed. It now
  receives the unit name directly from the caller via `deploy_socket_name()`.

---

## [0.4.12] - 2026-04-04

### Fixed
- **Bootstrap step 4 always pins server-side fraisier to the client version** (#101) — `uv tool install`
  was skipping the install if fraisier was already present on the server, leaving a stale version.
  It now runs `uv tool install --force fraisier==<client_version>` unconditionally, ensuring the
  server and client are always in sync.

---

## [0.4.10] - 2026-04-04

### Fixed
- **Bootstrap step 10 validates each fraise individually** (#98) — `validate-setup` requires
  a positional `FRAISE` argument; the bootstrap command was calling it without one. It now
  iterates all fraises configured for the target environment, calling `validate-setup <fraise>`
  once per fraise and failing fast on the first error.

---

## [0.4.9] - 2026-04-04

### Added
- **`fraisier/naming.py`** — new `deploy_socket_name(env_config, env_key)` helper as the
  single source of truth for deploy socket unit names. Resolves in order:
  1. explicit `systemd_deploy_socket` field in environment config
  2. `fraisier-{env.name}.socket` derived from the environment's `name` field
  3. `fraisier-{env_key}.socket` derived from the environment dict key
- **`systemd_deploy_socket` config field** — optional per-environment override for the
  deploy socket unit name (validated against the same regex as `systemd_service`)

### Changed
- **Deploy socket unit names** now derived from the environment `name` field (e.g.
  `fraisier-api.myapp.io.socket`) instead of the verbose
  `fraisier-{project}-{fraise}-{env}-deploy.socket` pattern
- **`ListenStream` socket path** in generated units updated to match the new naming
  (`/run/fraisier/{socket_stem}/deploy.sock`)
- **`fraisier/scaffold/renderer.py`** — all consumers call `deploy_socket_name()`;
  `socket_unit_name` and `socket_stem` added to socket/service template contexts;
  `deploy_socket_name` registered as a Jinja2 global for use in templates
- **`fraisier/scaffold/diff.py`** — filter logic replaced: pre-computes the set of
  matching deploy unit paths from config instead of parsing filenames with a regex
- **`fraisier/bootstrap.py`** — `_enable_sockets()` now iterates all fraises for the
  target environment and enables each socket; returns a clear error if no fraises match
- **`fraisier/cli/main.py`** — `diagnose` command derives `socket_unit` and `socket_path`
  via `deploy_socket_name()`

### Fixed
- **Bootstrap enabled the wrong socket unit** (#95) — bootstrap was building
  `fraisier-{project}-{env}-deploy.socket`, missing the fraise name, causing
  `systemctl enable` to fail. Fixed as a side effect of centralising naming in #96.

---

## [0.4.3] - 2026-04-03

### Added

#### CLI Enhancements
- **New `fraisier logs <fraise> <env>` command** - Tail systemd journal logs for deploy daemons
  - Supports `--no-follow`, `--lines N`, `--since` options
  - Automatically resolves unit patterns from configuration
  - Uses `os.execvp` for proper signal handling

- **Enhanced `fraisier history` command** - Improved deployment history viewing
  - Positional arguments: `fraisier history <fraise> <env>`
  - `--json` flag for structured output
  - `--since` filtering with relative time parsing (7d, 24h) and ISO dates
  - Enhanced table with SHA (truncated) and "Triggered By" columns
  - Better duration formatting with time units

- **New `fraisier scaffold-diff` command** - Detect infrastructure drift
  - Compare generated scaffold files against installed system files
  - Unified diff output with file-level summaries
  - Supports filtering by fraise/environment
  - `--apply` flag for automatic re-installation (future enhancement)

- **Enhanced `fraisier ship` command** - Post-deployment verification
  - `--wait-deploy` flag polls health endpoint after shipping
  - `--deploy-timeout` option controls verification timeout (default 300s)
  - Shows progress during health polling with elapsed time
  - Supports multiple health endpoint version field names

- **Enhanced `fraisier trigger-deploy` command** - Synchronous execution
  - `--wait` flag blocks until deployment completion
  - `--follow` flag streams deployment logs in real-time
  - JSON result parsing from daemon responses

#### Daemon & Status Improvements
- **Enhanced deployment status display** - Real-time deployment visibility
  - `fraisier status` shows deploying/pending/failed states with elapsed time
  - Status file reading prioritizes over version comparison
  - Added "pending" state to deployment lifecycle

- **Improved daemon error diagnostics** - Better troubleshooting
  - Config search path display when config files not found
  - Project availability hints when fraise not in configuration
  - File existence checks in search locations

- **Rollback enhancements** - Safer rollback operations
  - `--dry-run` shows rollback plan without executing
  - Improved target resolution finds most recent successful deployment
  - Safety limit prevents rollback beyond 10 deployments (unless --force)
  - Better output with current vs target version display

#### Internal Improvements
- **Health polling system** - `fraisier.ship.health_poll` module
  - Robust HTTP polling with configurable timeout/intervals
  - Version extraction from multiple health endpoint field names
  - Progress display during long-running health checks

- **Scaffold drift detection** - `fraisier.scaffold.diff` module
  - File comparison with unified diff generation
  - Install path mapping from scaffold to system locations
  - Support for systemd, nginx, and sudoers file types

- **Enhanced status file management**
  - Daemon writes status updates during deployment lifecycle
  - Atomic status file operations with proper error handling

### Changed
- **Daemon result output** - Now writes JSON results to stdout for socket clients
- **Status computation** - Prefers status file data over version comparison
- **Rollback target selection** - Uses smarter algorithm for finding rollback targets

### Fixed
- **Config validation** - Better error messages for missing fraises/environments
- **Socket communication** - Improved response parsing in trigger-deploy

### Technical Details
- **8 major features** implemented across multiple phases
- **15+ new CLI commands/options** added
- **20+ test files** with comprehensive coverage
- **Zero breaking changes** - Full backward compatibility maintained
- **Enterprise-grade reliability** with proper error handling and timeouts

---

## [1.0.0] - 2026-03-15

Initial release of Fraisier deployment management system.

### Added
- Core deployment functionality for multiple providers (Docker Compose, API, ETL)
- Configuration-driven deployment with `fraises.yaml`
- Systemd socket-activated deployment daemons
- Scaffold generation for infrastructure files
- Version management and git integration
- Database migration support via confiture
- Comprehensive testing framework
- Rich CLI with progress indicators and error handling

**⚠️ Root helpers (#433): one-time operator steps on every host.** Until they are
done, the root helpers keep running the deploy user's copy, `fraisier doctor` fails
`root_unit_exec_trust`, and the scaffold-install-helper answers every config-changing
deploy with "pending": the deploy stops and names the operator step.

1. Install the root copy. `sudo fraisier` cannot find it yet, so do it by hand, with
   the version the deploy copy runs (`fraisier --version`):

       sudo mkdir -p /usr/local/lib/fraisier-root
       curl -LsSf https://astral.sh/uv/0.9.18/install.sh | sudo env -i HOME=/root \
         PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
         UV_INSTALL_DIR=/usr/local/lib/fraisier-root/uv UV_NO_MODIFY_PATH=1 sh
       sudo chown -R root:root /usr/local/lib/fraisier-root/uv
       sudo chmod -R go-w /usr/local/lib/fraisier-root/uv
       sudo env -i HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
         UV_TOOL_DIR=/usr/local/lib/fraisier-root/tools \
         UV_TOOL_BIN_DIR=/usr/local/lib/fraisier-root/bin \
         UV_PYTHON_INSTALL_DIR=/usr/local/lib/fraisier-root/python \
         UV_CACHE_DIR=/usr/local/lib/fraisier-root/cache \
         UV_PYTHON_PREFERENCE=only-managed UV_NO_CONFIG=1 \
         /usr/local/lib/fraisier-root/uv/uv tool install --python 3.14 fraisier==VERSION
       sudo ln -sfn /usr/local/lib/fraisier-root/bin/fraisier /usr/local/bin/fraisier
       sudo ln -sfn /usr/local/lib/fraisier-root/bin/fraisier-root-upgrade \
         /usr/local/bin/fraisier-root-upgrade

   A new host bootstrapped with this release gets it from `fraisier bootstrap`.
2. Run `sudo fraisier scaffold-install` and read the diff it shows: the root helper
   units now name the root copy, and it writes the root policy. From now on run it
   only as root. The non-root form, and `--output-dir`, are refused.
3. Run `fraisier doctor`: `root_unit_exec_trust`, `root_helper_version_skew` and
   `root_fraisier_command` should pass.

**What a deploy now stops on.** A deploy may still change the content of the units
the policy lists, such as the app unit, the deploy services, the webhook and the
retention and prune timers. It stops, and leaves the host as it was, when its render
changes anything only an operator may install:
- any **nginx** file;
- **sudoers**. A changed `install.command` re-bakes the sudoers fallback (#279), so it
  now stops the deploy until the operator runs `sudo fraisier scaffold-install`.
- a socket, a root helper's unit (a new app service in the systemctl-helper
  allowlist, a new unit-installer `--allow` pair, a pgBackRest spec);
- a unit, user or directory the policy has never seen: a new fraise, environment or
  timer;
- a unit that fails the allowlist.

The operator runs `sudo fraisier scaffold-install` against the deployed commit's
`fraises.yaml`. For example, `git -C <app_path> show <sha>:fraises.yaml >
/tmp/fraises.yaml`, then `sudo fraisier -c /tmp/fraises.yaml scaffold-install`. Then
redeploy. After a self-upgrade, also run `sudo fraisier-root-upgrade <version>`
(`root_helper_version_skew` says when): the two copies render the same units only
when they are the same version.

**`retain.user: root` is refused**, and so is a `service.user`/`service.group` of
`root` or `0`. A retention prune runs the deploy user's copy of fraisier, so as root it
ran deploy-owned code as root. Set `retain.user` to the corpus owner, for example
`postgres`.
