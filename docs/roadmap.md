# Roadmap

Everything previously listed on this roadmap shipped in `0.3.0b1`, and the current
release branch adds custom filter classes, quick list tabs, chained comboboxes,
prepopulated fields, record internal notes, per-site configuration, pluggable import
storage, prebuilt static bundles, and `manage.py vantage_cleanup`. See the
[changelog](https://github.com/Pythondeveloper6/django-vantage/blob/main/CHANGELOG.md)
for details, and open an issue in the
[issue tracker](https://github.com/Pythondeveloper6/django-vantage/issues) to vote on
or propose what comes next.

## Planned (`0.4.0`)

- **Parameterized actions (`@action(..., form=...)`):** attach a Django `Form` to bulk or row actions so operators can supply parameters (reason, assignee, amount) before running.
- **Read-replica routing (`VANTAGE["READ_DATABASE"]`):** route heavy list, export, chart, report, and data-quality reads to a configured read replica.
- **Conditional form fields (`ModelPanel.show_when`):** declaratively show or hide fields based on other field values.
- **IP / CIDR allowlist & session revocation (`VANTAGE["ALLOWED_IPS"]`):** restrict panel access to trusted networks and revoke active staff sessions in one click.

## Exploring (`0.5.0+`)

- Quick-create (`+`) modal on FK comboboxes, side-by-side record compare/diff, structured `JSONField` editor, SIEM audit streaming, scheduled/future-dated changes, and multi-step `Wizard` layouts. See [TODO.md](https://github.com/Pythondeveloper6/django-vantage/blob/main/TODO.md) for the full engineering backlog.

## Shipped in 0.3.0b1

### Records

**[History with point-in-time restore](history.md).** See a record exactly as it was on
a given date, rebuilt from the [audit log](permissions.md#the-audit-log), and restore
some or all of its fields from there.

**[Approval workflows](approvals.md).** Mark fields that need a second pair of eyes:

```python
requires_approval = ["price", "status"]
```

A change to one of them waits for someone with permission to approve it before it is
saved.

### Access and security

**[Two-factor sign-in](two-factor.md).** Authenticator-app codes (TOTP), which you can
require for superusers or for chosen [roles](roles.md).

**[Field-level permissions](field-permissions.md).** "Support can see `price` but not
change it", set in the roles matrix next to the model permissions, and enforced on every
page, export and the JSON API, the same way [sensitive fields](sensitive-fields.md) are.

### Getting data out

**[Scheduled reports](reports.md).** Subscribe to a [saved view](lists.md#saved-views)
and get it as a CSV by email every day, week or month.

**[Webhooks](webhooks.md).** Send a signed POST to a URL you choose when a record is
created, changed or deleted, with a delivery log and automatic retries.

### Everywhere

**[A layout for phones](phones.md).** Lists become cards on small screens, and bulk
actions move to a bottom sheet, so the panel is usable away from a desk.
