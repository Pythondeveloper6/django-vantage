"""``manage.py vantage_cleanup`` — run all Vantage housekeeping sweeps in one command.

Wires up background-job sweeping (``vantage.jobs.sweep``) alongside expired undo
snapshots, finished webhook deliveries, finished scheduled-report runs, and old
AI-agent runs. Run it daily from cron (or a scheduled task) instead of wiring up
separate cleanup jobs per table.

Each target fails soft so a missing table (for example before a migration) or a
transient error in one subsystem never prevents the remaining targets from running.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

DEFAULT_AGENT_RUN_RETENTION_DAYS = 90

TARGETS: tuple[str, ...] = ("jobs", "undo", "webhooks", "reports", "agent_runs")


def _horizon(days: float) -> dt.datetime:
    return timezone.now() - dt.timedelta(days=days)


def _sweep_jobs(*, days: int | None, dry_run: bool) -> int:
    from vantage import jobs
    from vantage.conf import vantage_settings
    from vantage.models import VantageJob

    if not dry_run:
        return jobs.sweep(days=days)
    window = (
        days
        if days is not None
        else int(getattr(vantage_settings, "JOB_RETENTION_DAYS", jobs.RETENTION_DAYS))
    )
    return VantageJob.objects.filter(
        status__in=VantageJob.TERMINAL, created_at__lt=_horizon(window)
    ).count()


def _sweep_undo(*, days: int | None, dry_run: bool) -> int:
    from vantage import undo
    from vantage.models import UndoEntry

    del days  # Undo entries carry their own per-row expires_at window.
    if not dry_run:
        return undo.purge_expired()
    return UndoEntry.objects.filter(expires_at__lte=timezone.now()).count()


def _sweep_webhooks(*, days: int | None, dry_run: bool) -> int:
    from vantage import webhooks
    from vantage.conf import vantage_settings
    from vantage.models import WebhookDelivery

    if not dry_run:
        return webhooks.sweep(days=days)
    window = days if days is not None else float(vantage_settings.WEBHOOKS_RETENTION_DAYS)
    return WebhookDelivery.objects.filter(
        status__in=WebhookDelivery.TERMINAL, created_at__lt=_horizon(window)
    ).count()


def _sweep_reports(*, days: int | None, dry_run: bool) -> int:
    from vantage import reports
    from vantage.conf import vantage_settings
    from vantage.models import ReportRun

    if not dry_run:
        return reports.sweep(days=days)
    window = days if days is not None else float(vantage_settings.REPORTS_RETENTION_DAYS)
    return ReportRun.objects.filter(
        status__in=ReportRun.TERMINAL, created_at__lt=_horizon(window)
    ).count()


def _sweep_agent_runs(*, days: int | None, dry_run: bool) -> int:
    from vantage.conf import vantage_settings
    from vantage.models import AgentRun

    default_days = getattr(
        vantage_settings, "AGENT_RUN_RETENTION_DAYS", DEFAULT_AGENT_RUN_RETENTION_DAYS
    )
    window = days if days is not None else int(default_days)
    qs = AgentRun.objects.filter(last_seen_at__lt=_horizon(window))
    if dry_run:
        return qs.count()
    deleted, _per_model = qs.delete()
    return deleted


_HANDLERS: dict[str, tuple[str, str, Callable[..., int]]] = {
    "jobs": ("finished job", "finished jobs", _sweep_jobs),
    "undo": ("expired undo entry", "expired undo entries", _sweep_undo),
    "webhooks": ("old webhook delivery", "old webhook deliveries", _sweep_webhooks),
    "reports": ("old report run", "old report runs", _sweep_reports),
    "agent_runs": ("old agent run", "old agent runs", _sweep_agent_runs),
}


def _parse_only(raw: list[str] | None) -> list[str]:
    if not raw:
        return list(TARGETS)
    selected: list[str] = []
    seen: set[str] = set()
    for item in raw:
        for part in item.split(","):
            name = part.strip()
            if not name:
                continue
            if name not in _HANDLERS:
                valid = ", ".join(TARGETS)
                raise CommandError(f"Unknown cleanup target {name!r}. Choose from: {valid}.")
            if name not in seen:
                seen.add(name)
                selected.append(name)
    if not selected:
        raise CommandError("At least one cleanup target must be selected.")
    return selected


class Command(BaseCommand):
    help = (
        "Sweep old Vantage operational records: finished background jobs, expired undo "
        "entries, finished webhook deliveries, finished report runs, and old agent runs."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many rows would be removed without deleting anything.",
        )
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help=(
                "Override the retention window (in days) for jobs, webhooks, reports, "
                "and agent runs."
            ),
        )
        parser.add_argument(
            "--only",
            action="append",
            default=None,
            help=(
                "Restrict cleanup to specific targets (repeatable or comma-separated): "
                + ", ".join(TARGETS)
                + "."
            ),
        )

    def handle(self, *args, **options):
        dry_run: bool = options["dry_run"]
        days: int | None = options["days"]
        if days is not None and days <= 0:
            raise CommandError("--days must be a positive integer.")

        selected = _parse_only(options["only"])
        verb = "Would remove" if dry_run else "Removed"
        total = 0

        for name in selected:
            singular, plural, handler = _HANDLERS[name]
            try:
                count = handler(days=days, dry_run=dry_run)
            except Exception as exc:
                # Fail soft per target so one error never blocks the remaining sweeps.
                self.stderr.write(f"{name}: skipped ({exc})")
                continue
            total += count
            label = singular if count == 1 else plural
            self.stdout.write(f"{verb} {count} {label}.")

        if dry_run:
            self.stdout.write(
                f"Dry run complete: {total} row{'' if total == 1 else 's'} would be removed."
            )
        else:
            self.stdout.write(f"Cleanup complete: {total} row{'' if total == 1 else 's'} removed.")
