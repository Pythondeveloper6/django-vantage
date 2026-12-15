# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

While the version is below `1.0` the public API may change between minor versions.
Anything that would be a breaking change after 1.0 is listed under **Changed** with the
word *breaking*, so the log is useful either way.

## [Unreleased]

## [0.3.0b1] — 2026-11-11

First beta. The whole roadmap: seven features, each built on its own branch and merged into the
release branch, then a security review and a visual check of the result, with every
finding fixed. On top of that, production-readiness work: an API stability policy and
upgrade checker, access review and break-glass access, single sign-on role mapping,
read-only legacy tables, notifications, metrics, a fuller JSON API with OpenAPI,
adoption tooling, complete Arabic catalogues, database CI and a second security review,
followed by a third covering field reveal, saved views, reports and exports, webhook
delivery and two-factor internals.
Eleven migrations were added (`0016`–`0026`), so run `migrate` after upgrading
(`manage.py vantage_upgrade_check --from 0.2.0a2` lists everything).

### Known limitations

- **Changes made outside the panel are opt-in.** With `TRACK_EXTERNAL_CHANGES` they reach
  the audit log and history; `QuerySet.update()`, `bulk_create()` and raw SQL send no
  signals and are never seen. Approvals still apply only to panel writes.
- **Two-factor sign-in covers the panel.** Django's admin is held to it only when
  `vantage.twofactor.AdminTwoFactorMiddleware` is installed (`check --deploy` warns,
  `vantage.W095`), and other login views not at all. TOTP only (multiple authenticator
  devices per person are supported, but not WebAuthn/passkeys).
- **Webhooks are global.** A hook receives every model's changes across all tenants, so
  treat `vantage.manage_webhooks` as superuser-equivalent in a multi-tenant project.
  Delivery is at least once and unordered, and the signing secret is stored as is, since
  a signature is computed from it.
- **Field permissions do not reach panel author code**: method columns, custom
  templates, slots, callable stats and `save_model`. A `__str__` that prints a hidden
  value is replaced only in autocomplete, global search and API labels.
- **Approvals are not offered on bulk edit**, which refuses a guarded field instead, and
  creating a record is never held. A custom action is kept from non-approvers only when
  it lists the field in `undo_fields`.
- **History cannot reconstruct** foreign keys, files, binary or sensitive fields, and a
  field a bulk action may have touched since is shown but not restorable.
- **Scheduled reports are CSV only**, with no per-recipient unsubscribe.
- **The phone layout** covers lists, forms, detail pages and the new screens; the board,
  calendar, gallery and map views are unchanged, and nothing was tested on real iOS
  hardware.
- New strings are not yet in the `.po` catalogues.

### Added

#### AI-agent access (opt-in, `VANTAGE["AGENTS"]`)

- Agent identities: a service user plus a Bearer token (`vta_…`, shown once, only a
  hash stored) that can only narrow access: read or write, allowed models, delete
  permission, approval requirement, expiry, rate limit and a write budget per run.
  `manage.py vantage_agent create|list|revoke|rotate|undo-run`. Migration `0026`.
- Everything an agent does is audited with the agent, the run and the owner it acts for;
  an Agent activity page and `vantage_agent_activity` export.
- Panels can set `agent_access` and `agent_hidden_fields`; `AGENT_DEFAULT_ACCESS`
  defaults to `"read"`.
- Dry run (`?dry_run=1`) on API writes, approvals for agent updates (HTTP 202), undo of
  a whole run, and a guard so bulk delete actions need delete permission.
- An MCP server over HTTP (`_/mcp/`) and stdio (`manage.py vantage_mcp --agent NAME`)
  whose tools call the JSON API; results are scrubbed and wrapped as untrusted data.
- `manage.py vantage_describe` and `llms.txt` / `llms-full.txt` for coding agents.
- Settings: `AGENTS`, `AGENT_RATE_LIMIT_PER_MINUTE`, `AGENT_MAX_FIELD_CHARS`,
  `AGENT_DEFAULT_ACCESS`, `AGENT_ALLOWED_ORIGINS` (all code-only, provisional).

#### History outside the panel and password reset

- `TRACK_EXTERNAL_CHANGES` (False, `"*"` or a list of models) records saves, deletes and
  many-to-many changes made by the shell, scripts and signals in the audit log and
  history, marked "outside the panel"; never recorded twice, no queries for untracked
  models, never breaks the caller's save. `TRACK_EXTERNAL_WEBHOOKS` (off) sends them to
  webhooks. The audit page gets a Source filter.
- `PASSWORD_RESET` (off): a reset flow on the sign-in page with Django's token
  generator and email backend, `PASSWORD_RESET_TIMEOUT_MINUTES`,
  `PASSWORD_RESET_BASE_URL`, three `RATE_LIMITS` keys, checks `vantage.E126` and
  `vantage.W117`. No account enumeration, single-use links, other sessions signed out,
  two-factor never bypassed, audit entries without secrets.

#### Adopting from django.contrib.admin

- `manage.py vantage_adopt`: a per-model, per-attribute mapping report for a
  `django.contrib.admin` site (`translated` / `needs panel code` / `unsupported`, with the
  Vantage equivalent), `--format json`, `--app`, `--strict` for CI, and `--write` for
  starter `panel.py` files that never overwrite without `--force`.
- The contrib.admin adapter translates `formfield_overrides` onto
  `ModelPanel.formfield_overrides`.
- `vantage_scaffold --from-db` (unmanaged models via `inspectdb` plus read-only panels, with
  `--table`, `--exclude-table`, `--database`, `--include-views`) and `--preset
  crm|ecommerce|saas` with `--map role=Model` for a starter dashboard.
- Docs: migrating from django.contrib.admin, plugin compatibility, comparison with Unfold
  and admin themes, and benchmarks. `scripts/benchmark.py` times the main pages on N rows.

#### API stability and upgrade checks

- A written [API stability and deprecation policy](docs/api-stability.md). Every
  `VANTAGE` setting and declarative `ModelPanel` attribute is classified, in
  `vantage.deprecation`, as *stable* (frozen; changed only through a deprecation cycle
  of at least two minor releases) or *provisional* (new since the last release). The
  test suite fails on an unclassified addition.
- `VantageDeprecationWarning`, and the machinery behind it: a deprecated setting or
  panel attribute keeps working, warns, and a renamed one is carried to its new name.
- `manage.py vantage_upgrade_check`: unknown, deprecated and provisional settings,
  deprecated or removed panel attributes, panel configuration errors, unapplied
  migrations and an unsupported Django, plus the upgrade notes since `--from VERSION`.
  Text or JSON output; exits `1` at `--fail-level` for CI.

#### Image lightbox

- A plain click on an image thumbnail opens the original in a `<dialog>` lightbox; the
  thumbnail stays a link that opens a new tab without JavaScript or with a modifier key.

#### Notifications

- `VANTAGE["NOTIFICATIONS"]` sends approval requests and decisions, webhook deliveries
  out of retries and failed background jobs to Slack, Microsoft Teams or email
  (including "everyone who may approve this model"). Messages carry no field names or
  values, chat posts use the webhook client's network guard, and delivery happens after
  commit without ever failing the save. See [Notifications](docs/notifications.md).

#### Metrics, slow-request logging and a runbook

- A Prometheus endpoint at `_/metrics/` (off until `VANTAGE["METRICS"]`; bearer
  `METRICS_TOKEN` compared in constant time, or a signed-in superuser): jobs, webhook
  deliveries, report runs and approval requests by status, undo entries, and
  per-process request counters. No new dependency.
- `vantage.metrics.SlowRequestMiddleware` logs panel requests slower than
  `SLOW_REQUEST_MS` to `vantage.requests` with structured fields.
- An [operations runbook](docs/runbook.md): what to alert on, and what to do when data
  is being changed wrongly, a credential leaks, a deletion needs reversing, or jobs and
  webhooks are stuck.

#### Single sign-on role mapping

- `VANTAGE["ROLE_MAPPING"]` maps identity-provider groups (OpenID Connect claims from
  Entra ID, Okta, Keycloak and others) onto roles at every sign-in, through
  `vantage.identity.sync_roles` and adapters for mozilla-django-oidc, django-allauth and
  python-social-auth. Only mapped roles are managed, removal follows the directory,
  nothing becomes a superuser or creates a role, and every change is audited. See
  [Single sign-on](docs/single-sign-on.md).

#### Read-only models for databases the project does not own

- `ModelPanel.read_only` refuses add, delete and field changes on one model for
  everyone, superusers included; `ModelPanel.editable_fields` keeps an allowlist of
  fields changeable on existing rows, enforced through the field-permission layer so
  every write path honours it. `VANTAGE["UNMANAGED_READ_ONLY"]` applies it to every
  `managed = False` model. Checked by `vantage.E122` and `vantage.E123`. See
  [Read-only models](docs/permissions.md#read-only-models-and-legacy-databases).

#### Widget overrides

- `ModelPanel.formfield_overrides`, with `django.contrib.admin`'s shape and semantics
  (keyed by model field class, matched along its MRO), and `ModelPanel.widgets`, a
  widget per field name. Both change the control only: validation, tenancy scoping of
  relation choices, upload checks and write-only sensitive fields are unaffected.
  Checked by `vantage.E120` and `vantage.E121`. See
  [Overriding a widget](docs/forms.md#overriding-a-widget).

#### JSON API: bulk actions, saved views, import/export, uploads, OpenAPI

- JSON API: bulk actions (`_actions/`, filter selection, `dry_run`, confirmation, job
  hand-off), saved views, CSV import (dry run by default) and filtered export,
  multipart file uploads through the media validators, and an OpenAPI 3.1 document at
  `_/api/openapi.json` filtered per user, plus `manage.py vantage_openapi`.

#### Rich-text editor

- Fields that hold HTML (a field class named like `richtext`, `wysiwyg` or `html`, or a
  name ending `_html`) open in a small WYSIWYG editor: bold, italic, code, links,
  headings, lists and quotes. One static JavaScript file ships in the wheel (no Node step)
  and loads as an external script, so it works under a strict Content-Security-Policy.
  Without JavaScript the field is a textarea holding the HTML.
- The value is sanitised against an allowlist on save (web forms, bulk edit, inline rows
  and the JSON API) and again when drawn, so rows written by a script or another
  application cannot put markup on a page. `RICHTEXT_EXTRA_TAGS`,
  `RICHTEXT_EXTRA_ATTRIBUTES` and `RICHTEXT_URL_SCHEMES` can only widen the list; active
  content cannot be switched on. `RICHTEXT_EDITOR = "markdown"` or a panel's
  `markdown_fields` keep the older markdown toolbar. See [Rich-text fields](docs/rich-text.md).

#### Excel and PDF export

- `?export=xlsx` and `?export=pdf` on every list, and `?format=xlsx|pdf` on the JSON
  API export endpoint. Same columns, rows, masked fields, field permissions and
  permission checks as CSV; no new dependency (both files are written with the standard
  library). Text cells and the header row get the same spreadsheet-formula defusing as
  CSV. Excel files stop at the sheet limit of 1,048,576 rows; long PDF cells are cut with
  `...`. See [Export](docs/lists.md#export).

#### History with point-in-time restore

- Each record has a **History** page, linked from its detail page, that lists its audit
  entries and shows the record as it was after any of them, or at any date and time,
  next to how it is now. Values are replayed from the audit log and only shown as known
  when the log agrees with itself and with the current row; anything else is labelled
  with the reason instead of guessed. See [History](docs/history.md).
- Tick fields to **restore** them. The restore saves through the panel's edit form, with
  its validation, `save_model`, tenancy and optimistic-lock checks, needs `change`, and
  writes its own "restored as of" audit entry.
- `ModelPanel.history = "view"` shows history without restore; `False` removes the page
  (`vantage.E091`, `vantage.E092`). `save_form()` and `audit.log_form_save()` accept an
  `action_name`.

#### Approval workflows

- `requires_approval = ["price", "status"]` makes a change to those fields wait for
  someone with `<app>.approve_<model>` (or a superuser). The rest of the edit saves as
  usual. Covers the edit page, history restore, inline editing, board moves, the JSON
  API (answers `202` with `pending`) and import. See [Approvals](docs/approvals.md).
- An **Approvals** page with a count in the navigation, and a banner on a record while a
  change to it is waiting. Approving saves through the normal save path and is refused
  if the field has moved since; rejecting needs a reason; nobody approves their own
  request. Every step is audited, and the `updated` webhook fires only when the change
  is applied.
- `Page.get_badge(request)` lets a custom page show a live count beside its navigation
  entry. Checks `vantage.E105`–`vantage.E108`.

#### Two-factor sign-in

- Authenticator-app codes (TOTP, RFC 6238), set up from the account page with a QR code
  drawn by the package, a key for manual entry, and confirmation by code. Ten
  single-use recovery codes are shown once and stored as hashes. See
  [Two-factor sign-in](docs/two-factor.md).
- `TWO_FACTOR_REQUIRED_SUPERUSERS` and `TWO_FACTOR_REQUIRED_ROLES` require it; anyone
  required who has not set it up is sent to set-up before anything else in the panel,
  the API and autocomplete included. Also `TWO_FACTOR`, `TWO_FACTOR_ISSUER`,
  `TWO_FACTOR_MAX_ATTEMPTS` and `TWO_FACTOR_LOCKOUT_SECONDS`.
- A superuser-only screen to reset someone's two-factor sign-in, audited, and
  `manage.py vantage_two_factor_reset <username>`. Checks `vantage.E095`–`vantage.E097`
  and `vantage.W095`.
- **Several authenticator devices per person** (up to five), each with a name. A code
  from any confirmed device signs you in; the lockout is counted per device, and a wrong
  answer is counted on every unlocked device before it is compared, so extra devices give
  no extra guesses. Adding or removing a device asks for a current code or the password.
  Recovery codes now belong to the person, not to a device. Resetting one device leaves
  the others working; "Reset all" and `vantage_two_factor_reset` remove every device.

#### Field-level permissions

- Per role, any field can be **hidden** (gone from lists, filters, search, sorting,
  cards, list views, stats, detail, forms, exports, the API, import, history, audit
  diffs, autocomplete and data quality) or **read-only** (shown, but refused on the
  server by every write path). Several roles combine most-permissively, like Django's
  model permissions; superusers are never restricted. See
  [Field-level permissions](docs/field-permissions.md).
- A **Fields** column in the roles matrix, with the existing review step and audit
  entry. `ModelPanel.field_permissions = {"Support": {"price": "readonly"}}` sets rules
  in code as a floor under the stored ones (`vantage.E110`–`vantage.E114`).
  `PanelPermissions.field_access()` and `has_field_perm()` for custom resolvers.
- Approvals respect them: deciding a request needs write access to every field in it,
  and a hidden field is never named on approval screens or in their audit entries.

#### Scheduled reports

- Subscribe to a saved view and get it as a CSV by email every day, week or month, at a
  time you choose. Sending to other addresses needs `send_reports_to_others`. See
  [Scheduled reports](docs/reports.md).
- Each send runs as the subscriber, with their permissions, tenant, field rules and
  masking as they are at that moment; a send for someone who has lost access is
  skipped with the reason logged.
- **My reports** and a System **Scheduled reports** page (`manage_reports`) with a send
  log, pause, resume, delete and send now. `manage.py vantage_reports` sends what is due
  from cron, through the job backend or inline, and never twice. Every email has a
  signed unsubscribe link that needs no sign-in.
- Settings `REPORTS`, `REPORTS_MAX_ATTACHMENT_MB`, `REPORTS_MAX_PER_USER`,
  `REPORTS_RETENTION_DAYS` and `REPORTS_BASE_URL`; checks `vantage.E115`–`vantage.E117`
  and `vantage.W115`.

#### Webhooks

- A System page to send a signed POST (HMAC-SHA256) to a URL you choose when a record is
  created, changed or deleted, with a delivery log, **Send test** and **Redeliver**, and
  a `vantage.manage_webhooks` permission. See [Webhooks](docs/webhooks.md).
- Deliveries are queued after commit through the job backend and retried with
  exponential backoff; without a queue they run in-process within a 3 second budget per
  save. `manage.py vantage_webhooks` sends due retries and sweeps old deliveries.
- Settings `WEBHOOKS`, `WEBHOOKS_ALLOW_PRIVATE_NETWORKS`, `WEBHOOKS_TIMEOUT`,
  `WEBHOOKS_MAX_ATTEMPTS`, `WEBHOOKS_BACKOFF_SECONDS` and `WEBHOOKS_RETENTION_DAYS`;
  checks `vantage.E100` and `vantage.E101`.

#### A layout for phones

- Below 40rem, list rows become cards and the bulk-action bar becomes a bottom sheet;
  other tables keep every column and scroll inside their own box. The navigation drawer
  gains a scrim, Escape and focus return. See [Phones](docs/phones.md).
- `card_fields` also picks the columns a phone card shows. Touch targets of at least
  44px, 16px fields so iOS does not zoom, and safe-area insets.

#### Access review and break-glass access

- An **access review** report: who can view, add, change and delete each model, and
  see, change or reveal each sensitive or restricted field, per person or per role,
  answered by the panel's own permission resolver. A screen linked from Roles with CSV
  and JSON downloads (each one audited), and `manage.py vantage_access_review`. See
  [Access review and elevated access](docs/access-review.md).
- **Break-glass access**: a role or permissions held for a capped number of minutes,
  with a reason, approved by a second person unless self-service is on. Expiry and
  revocation take effect at check time with no cleanup job; every step is audited; a
  banner shows while elevated, with a button to drop it. `manage.py vantage_break_glass`
  grants, revokes and lists from a shell. Migration `0021_elevated_access`.
- Settings `ACCESS_REVIEW_PERMISSION`, `BREAK_GLASS_PERMISSION`,
  `BREAK_GLASS_SELF_SERVICE` and `BREAK_GLASS_MAX_MINUTES`.

### Changed

- **Beta.** The package moves from alpha to beta: version `0.3.0b1` and the PyPI
  classifier `Development Status :: 4 - Beta`. Settings and panel attributes marked
  stable are frozen; there has still been no independent security audit.
- **A first runtime dependency.** `nh3` (the Rust `ammonia` HTML sanitiser, published
  as prebuilt wheels) is now installed with the package, for rich-text fields. A
  hand-written sanitiser was rejected because it is the kind of code that fails to
  mutation-based XSS.
- **Rich-text fields use the HTML editor by default** (visible to users). A field that
  held markdown or plain text opens in it as literal text; list such a field in the
  panel's `markdown_fields`, or set `RICHTEXT_EDITOR = "markdown"`, to keep the old
  toolbar. Tags outside the allowlist (images, tables, iframes) are removed the next time
  a record is saved.
- **Two-factor schema change** (migrations `0023`–`0025`): a person may have several
  devices, and recovery codes belong to the person. Existing devices and codes are
  carried over by the migrations. `vantage.twofactor.reset()` now returns the number of
  devices removed (still falsy when there were none) instead of a boolean.
- **The Arabic catalogues are complete** (`django` and `djangojs`, all six plural forms); the English catalogue was refreshed to match. Strings added later fall back to English until translated.
- **CSV and TSV exports neutralise spreadsheet formulas** (visible to users): a text
  cell that starts with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading
  `'`, in the Export button and in report attachments alike. Numbers, dates and
  booleans are unchanged.
- The model list's table rows carry `role="row"` and `role="gridcell"`.
- **Breaking:** a plain `FileField` now refuses web pages, SVG, XML and scripts unless
  the extension is listed in the new `VANTAGE["UPLOAD_ACTIVE_SUFFIXES"]`.
- `records.copy_children()` now needs a request with a user, and copies only what that
  user may add.

### Fixed

- **The wheel left out the scheduled-reports templates.** An unanchored `reports/` ignore
  rule also matched the package's own `templates/vantage/reports/` directory, and the
  build skips ignored paths even when they are tracked, so an installed copy raised
  `TemplateDoesNotExist` on every reports page. The rule is now anchored to the
  repository root, and a test fails if any tracked package file is matched by an
  ignore rule.

### Security

- AI-agent surface: Bearer tokens are accepted only on JSON API and MCP routes and are
  refused on every HTML route; a bad token never falls back to a session; only the
  prefix and a SHA-256 hash are stored and compared in constant time; a session plus a
  Bearer header still needs CSRF. Panel `agent_access` and `agent_hidden_fields` and
  sensitive fields are enforced in the API (reads, schema, exports, filters, sort,
  writes, dry run), the effective access being the lesser of identity and panel. Bulk
  delete actions need delete permission. The MCP endpoint checks `Origin`, caps the body
  at 1 MiB and never reads a session cookie.
- Second review of the agent surface, all fixed with regression tests: an agent's CSV
  import preview no longer saves rows (so no hooks or signals fire for rows that never
  exist); the undo-run endpoint is 404 when `AGENTS` is off and answers a run the caller
  may not undo exactly like a missing one; `X-Vantage-Run` keys are normalised (odd
  characters hashed, no truncation collisions); a service user with a usable password is
  refused; a tenant cached from a session cookie no longer scopes a Bearer request;
  the scrubber removes more invisible-character classes, bounds work on huge values and
  nesting depth; agents can only save private saved views; MCP rejects malformed
  `Content-Length`, bounds stdio lines and uses strict matches; `vantage_describe` masks
  credentials inside URL values. Documented limits: the write budget is per caller-chosen
  run (the rate limit is the hard ceiling), the plain JSON API is not scrubbed (MCP is),
  and the MCP Origin check ignores the scheme.
- Password reset: the answer is identical for known, unknown and rate-limited
  addresses, the `Host` is validated before any lookup, links use their own token salt
  and timeout, and pages send `no-store`.
- Two-factor, several devices: adding a device to an account that already has one, and
  removing a device, both require proof (a current code, a recovery code or the
  password); a wrong proof counts toward the lockout. A device is only ever looked up
  among the caller's own, a pending device cannot sign anyone in, and removing the last
  device switches two-factor off and deletes the recovery codes. Secrets and codes are
  never logged.
- Rich-text fields: HTML is cleaned by an allowlist sanitiser on save and on render
  (script and style elements with their contents, event handlers, `style` attributes and
  `javascript:`/`data:` URLs are removed; links always carry `rel="noopener noreferrer
  nofollow"`). Settings can only widen the allowlist, and asking for active content
  raises `ImproperlyConfigured`.
- Excel and PDF export go through the same query, masking and permission path as CSV
  and defuse spreadsheet formulas the same way; neither format has its own way to skip a
  check.
- Webhooks refuse private, loopback and link-local targets by default, including IPv6
  forms that wrap them, checked at send time against the address actually connected
  to. Redirects and proxies are never followed, and every delivery has a total
  wall-clock deadline. Sensitive fields are never sent.
- Two-factor: each attempt is counted before it is compared, so parallel requests
  cannot outrun the lockout; codes cannot be replayed; the stored secret is encrypted
  and bound to its user and enrolment; routes nested under `include()` are gated too.
- Scheduled reports re-check the subscription and the owner's two-factor status when
  they run; **Send now** is refused in read-only mode and limited to once a minute per
  report.
- `check --deploy` warns when Django's admin is mounted without the two-factor
  middleware (`vantage.W095`) and when report links would be built from the `Host`
  header (`vantage.W115`).
- Uploads: active content (web pages, SVG, XML, scripts) is refused on file fields
  unless a project opts in, the SVG scan decodes and normalises a file before checking
  it, and a stored file of such a type is linked as a download.
- A URL column links only `http`, `https`, `ftp` and `ftps` addresses.
- Child formsets on a parent's form respect the child model's row scoping, tenancy and
  `requires_approval`.
- Duplicating a record copies only children the user may view and add, and never their
  sensitive or hidden values.
- Dashboard table cards leave out fields hidden by field permissions.
- Role managers cannot change their own roles or membership, and a role named in code
  (field rules or a two-factor requirement) cannot be renamed.
- An adopted `ModelAdmin`'s `get_readonly_fields`, `get_exclude` and `get_fields` become
  read-only field rules; restrictive hooks that cannot be translated are a check error
  (`vantage.E041`). New panel hook `get_field_access(request)`.
- A background job started while impersonating is audited as the real account, and an
  all-tenants job resumes only for an actor who is still a superuser.
- The impersonation form validates its redirect target.
- CSV import bounds the input it hands to the dialect sniffer.
- Locked dependencies with published advisories were upgraded; CI actions are pinned to
  commit hashes, checkouts keep no credentials, and the release build does not use a
  cache.
- `ruff`'s security rules (`S`) are enforced on the package source.
- Two-factor: each lockout in a row lasts twice as long as the one before, up to a day,
  and a right answer resets the count (migration `0022`). A fixed five-minute lock still
  allowed over a thousand guesses a day against an account whose password was known.
- Only a superuser can set a superuser's password from the user's detail page; a staff
  account allowed to edit users could otherwise sign in as one.
- Saved views: the write endpoint only redirects to addresses on the same site (it was an
  open redirect through `next`), and only a view's owner can delete it, on the page and
  in the API. An "everyone" edit scope let any viewer delete a shared view, and every
  colleague's report subscription to it with it.
- Scheduled reports cannot be created or edited while impersonating, since a
  subscription keeps sending as the impersonated person after the session ends.
- Exports and report attachments quote any cell that is not a number, date, time,
  duration or UUID when it starts like a formula, rather than only `str` values, and
  quote header cells too.
- Webhooks: **Send test** and **Redeliver** are refused in read-only mode, and a field
  that is sensitive now is left out of a stored body when it is sent again or shown in
  the delivery log, even if it was not sensitive when the body was recorded.

## [0.2.0a2] — 2026-10-27

Everything in 0.2.0a1, which was tagged but never published to PyPI, plus:

### Fixed

- The deployment guide no longer says Vantage emits no CSP nonce and has no background
  worker. It now matches the security page (both inline blocks are nonced through
  `vantage.security.csp_context`) and the background-jobs docs (large bulk actions run
  as chunked jobs on Django Tasks, Celery or RQ).

## [0.2.0a1] — 2026-10-26

Six features, each built on its own branch and merged into `release/0.2.0a1`. Five
migrations were added (`0012`–`0015` in `vantage`, plus `shop/0002` in the demo), so run
`migrate` after upgrading.

### Known limitations

- **The per-person UI theme is a cookie**, not a column on the user, so it does not
  follow someone to another browser.
- **Undo is not offered everywhere.** A hard delete gets no Undo button when the cascade
  has delete signal receivers, a database-level `on_delete`, an overridden `delete()`, a
  binary column, or more than `UNDO_MAX_ROWS` rows. The delete itself still runs.
- **Masking is inferred from field names.** A secret kept in a field called `notes`
  needs `sensitive_fields`. Panel method columns, custom templates, slots and
  `list_stats` that read a sensitive field are not masked; see
  [Sensitive fields](docs/sensitive-fields.md#threat-model).
- **Roles are global.** With `ROLES_PERMISSION` widened, whoever is let in can search
  every user and see anyone's effective permissions; groups and users are not
  tenant-scoped.
- **Data quality row estimates and the skip threshold need PostgreSQL**; other databases
  sample the newest rows.
- New strings are not yet in the `.po` catalogues.

### Added

#### List views

- Any list can also be shown as a **Kanban board**, a **month calendar**, a **gallery**
  or a **map**, picked from a switcher in the list toolbar. Each view is inferred from
  the model (a status-like choices field, an event-like date, an image field, a
  `PointField` or latitude/longitude pair) and overridable in one line: `list_views`,
  `kanban_field`, `calendar_field`, `gallery_field`, `map_fields`, `card_fields`.
- Every view honours the current search, filters, trash, tenancy and permissions, and
  the stats strip still applies. The view is part of the URL (`?view=kanban`),
  remembered per person per model (migration `0012`), and stored in saved views.
- Kanban cards move by drag and drop or a keyboard-accessible "Move to…" menu that
  also works without JavaScript. A move goes through the same permission checks,
  `full_clean` validation, optimistic locking and audit log as inline editing. Column
  counts come from one aggregate and cards from one windowed query.
- **Group by** on the board and **Dates from** on the calendar pick the field the view
  is arranged by, from every eligible field (or `kanban_fields` / `calendar_fields`;
  `[]` hides the picker; sensitive fields are never offered). The choice is in the URL
  (`?by=`), kept in saved views and remembered per person (migration `0015`), and a
  card always moves within the field it was drawn under. `vantage.E078` and
  `vantage.E079` validate the lists.
- The map is a dependency-free, server-rendered SVG that fetches nothing by default;
  `VANTAGE["MAP_TILE_URL"]` opts into raster tiles.
- `vantage.E070`–`vantage.E076` validate the new attributes; `vantage_scaffold` writes
  the inferred views out.

#### Undo

- Deletes (record page and bulk), bulk edits, inline cell edits and the built-in
  Publish/Unpublish actions offer **Undo** in their toast for `VANTAGE["UNDO_WINDOW"]`
  seconds (default 10; `0` disables; `ModelPanel.undo = False` per model, checked by
  `vantage.E077`). Ctrl/⌘+Z redeems it outside text fields.
- Edits are restored only where nobody has changed the row since; soft deletes are
  un-trashed; hard deletes are snapshotted and restored with their original keys,
  refusing rather than overwriting if a key or unique value has since been taken.
- Tokens are single-use, stored hashed (`UndoEntry`, migration `0014`), bound to user
  and session, permission-checked again at redeem time, CSRF-protected and audit-logged.
- `delete_selected`, an opt-in built-in bulk delete that trashes where the model has a
  trash. `@action(undo_fields=[...])` and `@action(undo=...)` let custom actions offer
  Undo. `manage.py vantage_purge_undo` clears expired entries.

#### Data quality

- A **Data quality** page (System) and `manage.py vantage_data_quality`: a read-only
  audit of every registered model for empty-value rates, duplicate candidates, orphaned
  references (generic foreign keys included), values outside `choices`, suspicious
  dates, and empty or stale tables. Reports hold counts only, never row values; findings
  link to the pre-filtered list wherever the filter system can express them.
- Bounded and cached: sampling above `SAMPLE_SIZE` rows, per-check and per-page time
  budgets, a re-run button, and `--fail-on` for CI. Checks are pluggable
  (`vantage.dataquality.Check`, `@register_check`).
- `VANTAGE["DATA_QUALITY"]` (enable, permission, thresholds) and
  `ModelPanel.data_quality = False | [check names]` (`vantage.E063`).
- `Page.post(request)`: a custom page can handle a form POST.

#### Sensitive fields

- Sensitive fields are **inferred and masked** with no configuration: whole-word names
  (password, token, api_key, secret, ssn, iban, card_number, cvv, pin, otp, hash,
  signature, …) on value-bearing field types, any `Encrypted*Field`, and Django's
  `User.password`, which can never be revealed. `ModelPanel.sensitive_fields` overrides
  inference (`[]` switches it off); `VANTAGE["SENSITIVE_PATTERNS"]` extends or replaces
  the word list.
- Values render as a fixed-width `••••••••` (or `•••• 4242` for card and account
  numbers) on every surface: list cells and cards, the detail page, exports, the JSON
  API, search, the palette, autocomplete, inline and bulk editing, duplicate, import
  preview, audit history, and titles where a `__str__` contains a secret.
- Sensitive fields can never be searched, filtered, sorted or aggregated
  (`vantage.W090` warns when a panel declares one; `vantage.E090` rejects a bad
  `sensitive_fields`).
- **Reveal on click**: a rate-limited, audited `POST` answering with
  `Cache-Control: no-store`, gated by the new `vantage.reveal_sensitive` permission or
  `ModelPanel.can_reveal()`. The value re-masks after 30 seconds or on navigation.
- A **Set password** page next to a masked password hash. Sensitive inputs on edit
  forms are write-only: an empty submission keeps the stored value.

#### Roles & permissions

- A **Roles** screen (`_/roles/`, in the sidebar and palette) manages `auth.Group`s as
  roles: create, rename, duplicate, delete with an impact preview; a permission matrix
  (models by app, view/add/change/delete plus custom permissions, tri-state toggles,
  filter, keyboard navigation) saved atomically after a "+N / −M" review; members with
  a searchable picker; and any user's effective permissions with the source of each.
- Superusers only unless `VANTAGE["ROLES_PERMISSION"]` widens it, and a non-superuser
  can only grant what they hold. Concurrent edits conflict (409) instead of
  overwriting; every change is audit-logged; read-only mode is respected; the matrix
  costs a constant number of queries.

#### UI themes

- `VANTAGE["UI_THEME"]` selects a whole look. Ten ship: `vantage` (the original,
  byte for byte), `shadcn`, `slate`, `stone`, `zinc`, `rose`, `blue`, `green`, `violet`
  and `orange`. An explicit `BRAND_COLOR` or `BRAND_RADIUS` still wins.
- `VANTAGE["UI_THEMES"]` registers custom presets, which inherit from `vantage`.
- `VANTAGE["UI_THEME_TOGGLE"]` (on by default) lets each person pick a look from the
  account page, with a live preview and no flash on load. The site default is editable
  on the settings screen (migration `0013`).
- Every built-in preset is tested light and dark for 4.5:1 text contrast and 3:1
  form-field borders.

### Changed

- Card and panel borders read `--border-width`, and the bulk-action bar uses the shadow
  token, so presets can restyle both.
- The detail page shows sensitive fields masked instead of leaving them out.

### Fixed

- A record URL whose pk the field cannot parse (`/1/change/`) is a 404, not a 500.
- Custom pages no longer run `get_context()` twice per render.

## [0.1.0a1] — 2026-10-25

The first published pre-release. Everything below is new in it: the entries are
reconstructed from the commit history, which is the design record for this package and
worth reading directly — each commit explains why the shape is what it is and what was
rejected.

### Known limitations

Read these before deploying an alpha anywhere it matters.

- **The API is not frozen.** Attribute names, method signatures and settings keys may
  change in any `0.x` release; breaking changes will be marked *breaking* below.
- **No WCAG 2.2 AA claim.** The three blockers the first audit named are fixed (see
  *Fixed*), but the remaining findings and the lack of any screen-reader pass are
  listed in [Accessibility](docs/accessibility.md#4-known-gaps).
- **The CSV importer stashes uploads on local disk.** Preview and commit must reach
  the same filesystem: sticky sessions or a shared temp directory when running more
  than one process. See [Deployment](docs/deployment.md#exports-stream-imports-are-capped).
- **Exports have no row ceiling.** They stream, so memory is flat, but a very large
  table is exported in full.
- **Multiple sites share one settings dict.** Branding, `NAV` and the permission
  resolver are global.

### Added

#### The kernel

- `vantage.conf` — the `VANTAGE` settings dictionary, with defaults, derived values
  (`SITE_ACRONYM` from `SITE_TITLE`, `LOGO_DARK` from `LOGO`) and loud rejection of
  unknown keys with a did-you-mean suggestion. A typo must not silently produce a
  default-coloured panel.
- `vantage.registry` — registration, auto-registration with app and model exclusion
  patterns, and an `INCLUDE_ONLY` allowlist. Auto-registration never clobbers an
  explicit panel.
- `vantage.panels.ModelPanel` — the full attribute surface, every value defaulting to
  `None` meaning *infer*. Resolution is per attribute, which is the mechanism behind the
  guarantee that setting `list_display` overrides the columns and nothing else.
- `vantage.checks` / `vantage.panel_checks` — field paths validated at `manage.py check`
  time. Filters and search reject panel methods because they resolve in SQL;
  `list_display` accepts them because it renders in Python.
- `vantage.introspection` — the single facade over `Model._meta`, encoding the three
  documented traps: `ManyToOneRel`'s inverted flags, `GenericForeignKey` claiming
  `many_to_one` while `related_model` is `None`, and auto-created through models storing
  the owning class in `Meta.auto_created`.
- Autodiscovery via Django's `autodiscover_modules` contract, so a `panel.py` that raises
  cannot leave the site half-registered.

#### Inference

- `vantage.inference` — pure functions, model in and configuration out, with no database,
  request or settings access, which is what makes the engine table-testable.
  `infer_list_link`, `infer_list_display`, `infer_list_filter`, `infer_list_search` and
  `infer_ordering`. Sensitive field names (password, token, secret, api_key, hash…) are
  never shown, searched or filtered.
- `vantage.widgets` — 24 `FieldKind`s mapping every Django field to a control, replacing
  Django's 2005-era `formfield()` defaults: `type=email`, `type=url`, `type=number` with
  step derived from `decimal_places`, `maxlength` from `max_length`, `accept` from
  `FileExtensionValidator`, `pattern` on slugs. Django's `ModelForm` machinery is reused
  wholesale; only the widget mapping is ours.
- `vantage.optimizer.plan_related` — `select_related`/`prefetch_related` derived from the
  paths a page actually renders, so adding a column cannot reintroduce an N+1.
- `manage.py vantage_scaffold` — writes what inference decided out as an ordinary
  `panel.py` you then own. `--write` refuses to clobber an existing file without
  `--force`. The strongest test asserts the generated configuration passes the package's
  own system checks.
- `vantage.patterns` — detectors for soft delete, hierarchy, timeline, publishing and
  money, feeding trash views, tree rendering, date bucketing, inferred publish/unpublish
  actions and currency formatting.

#### Theme and rendering

- `vantage.color` — full sRGB ⇄ OKLab ⇄ OKLCH conversion with binary-search gamut
  clamping that gives up chroma rather than lightness. `accessible_pair` walks lightness
  only as far as it must to reach 4.5:1. Contrast is asserted numerically across the
  whole hue circle at 10-degree steps in both themes.
- `vantage.theme` — the token layer, adopting shadcn/ui's semantic-role token contract.
  Neutrals are fixed; only brand-derived tokens vary with `BRAND_COLOR`.
- The panel shell: `base.html`, nav derived from the registry, the list page, the theme
  toggle persisted to both `localStorage` and a cookie, distinguished empty states, and
  icons inlined as SVG so a strict CSP is workable.
- Light, dark and system themes, and RTL, both from day one.

#### List page

- Validated column sorting with a primary-key tiebreaker appended to every sort, because
  pagination over a column with duplicate values is otherwise unstable.
- `vantage.filters` — `ChoiceFilter`, `BooleanFilter`, `DateFilter`, `RelatedFilter` and
  `NumericRangeFilter`, with counts off by default, CHEAP/COSTLY/NEVER classification, a
  hard query budget, and the disjunctive self-exclusion rule so an unselected option
  never falsely reads zero.
- `vantage.stats` — `Stat` and `Chart` declared in Python and computed against the
  filtered queryset. Four stats cost one query; charts render as inline SVG whose
  segments separate by lightness rather than hue, so a `BRAND_COLOR` change and the dark
  theme both survive.
- `vantage.summary` — a per-column summary bar at the foot of every table, on by default
  and needing no configuration. The whole bar is one `aggregate()` call. It declines to
  compute what it would get wrong: identifiers stored as numbers, and anything reached
  through a join.
- Streaming CSV, JSON (newline-delimited) and TSV export, all honouring the active
  search, filters and sort, all `Cache-Control: no-store`.
- Time bucketing — day, week, month or year — computed from the rows already on the page
  rather than a second grouped query.
- Hierarchy rendering for self-referential models, with mptt and treebeard ordering
  handled natively and a plain self-FK arranged depth-first in Python.
- `vantage.listprefs` — per-list, per-user customisation from the UI: filters, facet
  counts, the stat strip, charts, the summary bar, visible columns and their order, page
  size and search fields. Resolution is UI override → `panel.py` → inference, with a
  per-user row always beating the site-wide default. Switching a section off removes its
  queries, not merely its markup.

#### Detail, forms and relations

- A read-only detail page showing fields the list omits by design, honouring
  `get_queryset` so multi-tenancy hooks actually scope access.
- Bounded related-record previews — the first few rows with the child panel's own
  columns, plus a count and a link through to the pre-filtered list. Five rows and a link
  cost the same two queries whatever the count.
- Create, edit and delete, with a cascade-delete preview showing the real tree of what a
  delete takes with it, counted.
- `vantage.layout` — the form layout DSL: `Tabs`, `Tab`, `Section`, `Row` as plain nested
  Python. A field the layout forgets is appended rather than dropped; a field it names
  that does not exist fails `manage.py check` (vantage.E017).
- Relation autocomplete: one endpoint for every model, with three guards — the target
  must be registered, the view permission is checked against the target model, and
  row-level `filter_queryset` applies. "Is there more" is answered by fetching one extra
  row rather than a `COUNT`.
- `vantage.inline` and `vantage.concurrency` — inline cell editing with optimistic
  concurrency.

#### Actions and bulk operations

- `@action` — ordinary panel methods with a decorator. `destructive`, `permission`,
  `max_rows` and `confirm` are declared alongside.
- Selection travels as a predicate plus an exclusion set, never as a list of primary
  keys, so selecting forty thousand rows costs the same as selecting three. The scope
  actually resolved is always reported back in words.
- `vantage.models.VantageJob` — one row per bulk action too large to run inline.

#### Site-wide features

- Dashboard widgets: `StatCard`, `ChartCard`, `TableCard`, `ListCard` and `TemplateCard`,
  on a four-column grid. `DefaultDashboard` means zero config still produces something
  worth looking at. Widgets fail independently and are permission-gated *before* render,
  so a widget over a forbidden model costs zero queries.
- Command palette (⌘K), global cross-model search, and a no-JS results page.
- Schema map derived from the registry, laid out server-side in Python, every node a
  link.
- Custom pages: a class, a title and a `get_context` method, with the URL, nav entry and
  rendering all defaulted, and a generic renderer for a page with no template.
- Declared navigation via `VANTAGE["NAV"]` — groups, order, labels, icons, badges, and
  arbitrary links. `NAV_UNLISTED` defaults to `append` so a forgotten model still
  appears.
- The audit log (`VantageLogEntry`) and its viewer.
- Saved views, with grants and per-user state.
- The CSV import wizard: upload, map columns, dry-run diff, commit.
- System health page — migrations, cache, database, task backend — superusers only.
- The in-panel settings screen: logo upload, brand colour, title and theme, editable by
  a superuser with the database value overriding the file.
- Read-only mode and user impersonation, both enforced in the permission layer.
- `vantage.slots` and `vantage.plugins` — extension points.
- `vantage.contrib.django_admin` — an adapter for projects with existing
  `contrib.admin` classes.
- `vantage-editors.js` — a dependency-free markdown toolbar for `richtext` fields,
  degrading to the plain textarea it enhances. File upload drag-and-drop is a separate
  feature, `upload.js`, wired through `vantage/widgets/file.html`.

#### Permissions

- Three concerns kept apart deliberately: model-level (may they see this section),
  object-level (may they act on this row, N=1 only) and queryset-level (which rows may
  they see, answered in bulk). `filter_queryset` exists so that a hundred-row page never
  runs a hundred uncached `has_perm(perm, obj)` calls.
- `GuardianPermissions` for row scoping, using `get_objects_for_user` with
  `accept_global_perms`. Opt-in, because whether object permissions should narrow the
  admin is a policy decision.
- django-guardian, django-rules and django-simple-history are used if present, never
  required.

#### Project infrastructure

- `example/` — a runnable "Northwind Supply" demo: 9 models covering the full spread of
  field types and relation shapes, a seeded RNG, and 200 orders backdated over 180 days.
- Guards on the stylesheets themselves (`tests/test_stylesheets.py`): no physical
  directions, so RTL keeps working from `dir="rtl"` alone; every colour from a token,
  with a single deliberate exception for neutral shadows; and anything animating must
  respect `prefers-reduced-motion`.
- CI over Python 3.12/3.13/3.14 × Django 5.2 LTS and 6.1, with Django `main` as an
  allowed failure; a lint job; an advisory type-check job; and a build job that installs
  the wheel into a clean virtualenv and renders a template out of it.
- `scripts/verify_wheel.py`, `tox.ini`, `.pre-commit-config.yaml`, `CONTRIBUTING.md`,
  `SECURITY.md` and `CODE_OF_CONDUCT.md`.
- A documentation site at <https://pythondeveloper6.github.io/django-vantage/>, built
  from `docs/` with MkDocs Material, checked with `--strict` on every pull request and
  published from `main` by `.github/workflows/docs.yml`.
- A logo, and screenshots of the demo in both themes, regenerated by
  `scripts/screenshots.py` from a pristine copy of the demo database.

### Changed

- The Django requirement is `>=5.2,<6.2`, and 6.0 joined the CI matrix. The bound
  moves only when a new Django joins the matrix — see CONTRIBUTING's *Supported
  versions*.

- Python floor raised to 3.12 — the intersection of Django 5.2 LTS and 6.x.
- *Breaking, pre-release:* `Section(title=...)` is keyword-only. The
  leading-string-is-the-title convenience was ambiguous: a section titled "Publishing"
  containing `status` was indistinguishable from a section containing the two fields
  `title` and `body`.
- Inferred actions apply only to panels that declare none. Merging them into a declared
  list meant a panel offering one action silently grew two more.
- `build_queryset` returns the unfiltered base alongside the filtered queryset, because
  the facet engine needs the base to compute a disjunctive count.
- `dashboards.creation_field` no longer delegates to `detect_timeline`; they answer
  different questions. The detector picks the best field to *group by* and prefers a
  domain date, while "recent records" needs the date the row came into existence.
- Query-count tests assert that rendering five rows and two hundred and five rows cost
  the same, with a ceiling, rather than asserting an exact number that legitimate
  features move.
- Package metadata: the `htmx` and `tailwind` keywords are gone — neither is used
  anywhere in the package — and the deprecated `License ::` classifier is dropped in
  favour of the PEP 639 `license` expression. The sdist now carries `tests/` so
  downstream packagers can run the suite.

### Fixed

#### In the release preparation

- The grid's "Keyboard shortcuts" switch now also silences `/` (it compared against a
  value the grid never writes) and the inline editor's `e` (it never checked).
- An empty linked cell names its record to assistive technology instead of announcing
  "link, dash", on the list grid, dashboard widgets and related blocks.
- `--input`, the form-field boundary, clears 3:1 against every surface in both themes;
  it was 1.27:1 in light and translucent in dark.
- The FAQ, security and settings pages describe the CSP nonce and the security
  settings as the code implements them.
- Every install, clone and advisory link names the real repository.
- `LOGO_DARK` is rendered: swapped in for the dark theme on the sidebar and both
  sign-in screens. It was resolved and editable, and shown nowhere.
- With a `LOGO` set, the collapsed sidebar shows the acronym tile instead of nothing.
- `THEME_TOGGLE = False` now also ignores a theme a user saved before it was turned off.
- An unreadable `BRAND_COLOR` or `BRAND_RADIUS` is a `manage.py check` error
  (`vantage.E004`, `vantage.E005`) instead of a failure on every page render.
- A trending stat on a list page compares with the period before the filtered one. The
  list never passed the stats engine its unfiltered rows, so filtering on the trend's
  own date field left nothing to compare with and every trend read as the whole total.
- The sidebar's dashboard item is highlighted only on the dashboard, not on every page
  of a panel mounted below the site root.
- The grid's row checkboxes no longer render as "☐…".
- On Django 5.2, inlines no longer grow an extra column for the parent link. Before
  Django 6.0 the inline formset appends that field to the list it is given, and the
  list it was given was the one that also named the columns.
- A self-referencing model on the schema map's top row keeps its loop on the canvas.

#### Earlier

- The dashboard card cap was acting as an access rule: `DefaultDashboard` capped at
  `MAX_DEFAULT_STATS` *before* filtering by permission, so a user who could see exactly
  one model whose model sorted outside the first twelve was served an empty dashboard.
- `vantage.SiteConfiguration`, `VantageLogEntry`, `SavedView`, `SavedViewGrant`,
  `SavedViewUserState` and `ListPreference` were auto-registering with Add/Edit/Delete
  forms. An editable audit log is not an audit log, and a generic CRUD form for a saved
  view routes around every permission rule in `savedviews.py`.
- Derived navigation listed custom pages without consulting `Page.has_permission`, so a
  gated page appeared in the sidebar for users who could not open it. For a page gated
  on something sensitive, the label itself is a disclosure.
- Audit hooks are placed relative to the transaction, not inside it: create and edit log
  *outside* (catching a logging error inside an atomic block still marks it for
  rollback), delete logs *before* (`Model.delete()` blanks the pk).
- `{% static %}` corrupted a URL the database layer had already resolved
  (`/media/vantage/logo.svg` became `/static/media/vantage/logo.svg`). A new
  `{% asset %}` tag passes resolved URLs through.
- The bulk-action `<form>` was never closed and ran to the end of the document,
  swallowing the pagination. There is now a test asserting open/close parity.
- The bulk-selection column vanished when a parallel change re-indented the table; the
  row checkbox now also carries the record's own label rather than a generic one.
- CSV import: encoding order is `utf-8-sig`, `utf-8`, `latin-1` — plain `utf-8` succeeds
  on a BOM file and glues the BOM to the first header. Binary is rejected before
  decoding, because `latin-1` decodes a PNG happily.
- CSV import: `CheckboxInput.value_from_datadict` reads the string `"0"` as `True`, and a
  CSV that writes 1/0 is entirely normal; the blind spot is closed before the widget sees
  the value.
- CSV import: foreign keys accept a label as well as a primary key, because the exporter
  writes `str(obj)`. Ambiguous matches are an error rather than a coin flip.
- Combining `Sum('total')` with `Count('posts')` in a single `aggregate()` inflates
  *both* through the join fan-out, not only the relational one. Stats are partitioned by
  which multi-valued relation they touch, and a single stat spanning two raises rather
  than lying.
- Messages were rendered per template, so a success message set before a redirect was
  never displayed and would later surface on an unrelated screen. They now render in
  `base.html`.
- URL ordering hazards: `add/` must precede the pk route, and because the pk converter is
  `path:`, `edit/` and `delete/` must be declared before the bare detail route. Both are
  asserted by a `resolve()` round trip.
- `@dataclass` installs its own `__init__` unconditionally, silently discarding the
  custom constructors the layout containers need; they are `init=False` now.
- Light-dismiss on the column popover is capture-phase, because a bubbled click arriving
  after the popover re-renders has a detached target.
- A missing `contenttypes` import in `models.py` had left the whole package unimportable.
- Three real contrast failures in hand-picked neutrals (light secondary text at 4.42:1,
  the light success surface at 4.34:1, white on the dark destructive surface at 3.42:1),
  all corrected by computing the required lightness.
- Inference: choice fields were offered as search targets (the column stores `draft`
  while the user types `Draft`), search ties broke alphabetically rather than on
  declaration order, and a `CharField(300)` was used as a column, which wrecks row
  height.

### Security

- Sort parameters reach `order_by`, so they are never trusted: a value is dropped unless
  it names a column currently in `list_display` **and** resolves to a concrete
  single-valued field path. Without the `list_display` restriction the sort parameter is
  an oracle for columns the panel deliberately does not expose.
- The autocomplete endpoint is a read API over arbitrary models; the target must be
  registered, the view permission is checked against the *target* model rather than the
  page the request came from, and row-level filtering applies.
- Declared navigation is presentation only. It reorders, renames and hides; it can never
  grant access. Naming a model in `NAV` does not make it reachable.
- A relation whose model the user cannot view is omitted from the detail page entirely
  rather than shown as a bare count — "this customer has 47 orders" is itself a leak.
- Read-only mode is enforced in the permission layer, before the superuser bypass,
  because it is a statement about the deployment rather than about who is asking.
- Impersonation is superusers only, never onto another superuser, refused for inactive
  accounts, and logged at warning level on both entry and exit.
- Permission-scoped exports are `Cache-Control: no-store`, so an extract does not sit in
  a shared cache.
- Aggregate aliases are positional, so a user-supplied choice key can never become an
  identifier.
- Sensitive field names are excluded from columns, filters, search, exports and audit
  diffs.

[Unreleased]: https://github.com/Pythondeveloper6/django-vantage/compare/v0.3.0b1...HEAD
[0.3.0b1]: https://github.com/Pythondeveloper6/django-vantage/compare/v0.2.0a2...v0.3.0b1
[0.2.0a2]: https://github.com/Pythondeveloper6/django-vantage/compare/v0.2.0a1...v0.2.0a2
[0.2.0a1]: https://github.com/Pythondeveloper6/django-vantage/compare/v0.1.0a1...v0.2.0a1
[0.1.0a1]: https://github.com/Pythondeveloper6/django-vantage/releases/tag/v0.1.0a1
