"""Regression tests for frontend JS, CSP templates, schema/models, vantage_cleanup, and docs."""

from __future__ import annotations

import datetime as dt
import io
import re
from pathlib import Path
from unittest import mock

import pytest
from django.apps import apps
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.template import Context, Template
from django.utils import timezone

import vantage
from tests.conftest import not_mysql
from vantage import models as vantage_models
from vantage.models import (
    AgentIdentity,
    AgentRun,
    ReportRun,
    ReportSubscription,
    SavedView,
    UndoEntry,
    VantageJob,
    VantageLogEntry,
    Webhook,
    WebhookDelivery,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "src" / "vantage" / "static" / "vantage"
TEMPLATES_DIR = REPO_ROOT / "src" / "vantage" / "templates" / "vantage"


# ── 1. Frontend JS ───────────────────────────────────────────────────────────


class TestFrontendJSFixes:
    def test_inlines_dispatches_vantage_content_event(self):
        src = (STATIC_DIR / "vantage-inlines.js").read_text(encoding="utf-8")
        assert 'new CustomEvent("vantage:content"' in src
        assert "bubbles: true" in src
        assert "detail: { root: row }" in src

    def test_richtext_listens_for_vantage_content_idempotently(self):
        src = (STATIC_DIR / "vantage-richtext.js").read_text(encoding="utf-8")
        assert 'addEventListener("vantage:content"' in src
        assert "data-richtext-ready" in src

    def test_editors_listens_for_vantage_content_idempotently(self):
        src = (STATIC_DIR / "vantage-editors.js").read_text(encoding="utf-8")
        assert 'addEventListener("vantage:content"' in src
        assert "data-markdown-ready" in src

    def test_richtext_toggle_code_unwraps_without_duplicating(self):
        src = (STATIC_DIR / "vantage-richtext.js").read_text(encoding="utf-8")
        assert 'exec("insertHTML", existing.innerHTML)' not in src
        assert "existing.parentNode" in src
        assert "parent.removeChild(existing)" in src

    def test_richtext_uses_css_escape_for_label_selector(self):
        src = (STATIC_DIR / "vantage-richtext.js").read_text(encoding="utf-8")
        assert "CSS.escape(textarea.id)" in src

    def test_richtext_safe_url_rejects_protocol_relative_and_javascript(self):
        src = (STATIC_DIR / "vantage-richtext.js").read_text(encoding="utf-8")
        match = re.search(r"var SAFE_URL\s*=\s*/(.+?)/i;", src)
        assert match is not None
        pattern = re.compile(match.group(1), re.IGNORECASE)

        # Allowed URLs
        for url in (
            "https://example.com/a?b=1",
            "http://example.com",
            "mailto:user@example.com",
            "tel:+15551234567",
            "/docs/intro",
            "#section-1",
            "relative/path.html",
        ):
            assert pattern.search(url) is not None, f"Expected safe URL to pass: {url}"

        # Rejected URLs (including protocol-relative //)
        for url in (
            "//evil.example/phish",
            "///evil.example/phish",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
        ):
            assert pattern.search(url) is None, f"Expected unsafe URL to fail: {url}"


# ── 2. Templates & CSP ───────────────────────────────────────────────────────


class TestTemplatesAndCSP:
    def test_list_template_has_no_inline_onsubmit(self):
        src = (TEMPLATES_DIR / "list.html").read_text(encoding="utf-8")
        assert "onsubmit=" not in src
        assert 'id="v-inline-form"' in src

    def test_500_template_is_csp_exempt_and_renders_with_empty_context(self):
        from vantage import security

        assert "vantage/500.html" in security.CSP_EXEMPT_TEMPLATES
        src = (TEMPLATES_DIR / "500.html").read_text(encoding="utf-8")
        assert "<script>" in src
        assert "<style>" in src

        tpl = Template(src)
        # Renders cleanly with empty context (no-DB fallback guarantee)
        bare = tpl.render(Context())
        assert "<script>" in bare
        assert "<style>" in bare

    @pytest.mark.parametrize(
        "rel_path",
        [
            "audit.html",
            "agents/activity.html",
            "agents/run.html",
        ],
    )
    def test_no_duplicate_vantage_audit_css_in_child_templates(self, rel_path):
        base_src = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
        assert "vantage-audit.css" in base_src
        child_src = (TEMPLATES_DIR / rel_path).read_text(encoding="utf-8")
        assert "vantage/vantage-audit.css" not in child_src

    def test_no_duplicate_vantage_listviews_css(self):
        switcher_src = (TEMPLATES_DIR / "partials" / "view_switcher.html").read_text(
            encoding="utf-8"
        )
        assert "vantage-listviews.css" not in switcher_src

        list_src = (TEMPLATES_DIR / "list.html").read_text(encoding="utf-8")
        assert list_src.count("vantage-listviews.css") == 1


# ── 3. Models, Exports & Migration ───────────────────────────────────────────


class TestModelsAndExports:
    def test_top_level_exports_include_all_dashboard_cards(self):
        for name in ("StatCard", "TableCard", "TemplateCard"):
            assert name in vantage.__all__
            assert getattr(vantage, name) is not None

    def test_models_all_contains_every_vantage_model(self):
        vantage_app_models = {m.__name__ for m in apps.get_app_config("vantage").get_models()}
        missing = vantage_app_models - set(vantage_models.__all__)
        assert not missing, f"Models missing from vantage.models.__all__: {missing}"

    def test_new_indexes_declared_on_models(self):
        wh_indexes = {idx.name for idx in WebhookDelivery._meta.indexes}
        assert "vantage_whdel_status_crt_idx" in wh_indexes

        arun_indexes = {idx.name for idx in AgentRun._meta.indexes}
        assert "vantage_arun_started_idx" in arun_indexes

        log_indexes = {idx.name for idx in VantageLogEntry._meta.indexes}
        assert "vantage_log_agent_crt_idx" in log_indexes

    @not_mysql
    @pytest.mark.django_db
    def test_saved_view_null_owner_uniqueness_enforced(self):
        SavedView.objects.create(owner=None, model_label="shop.order", name="Unpaid")

        # Duplicate ownerless view with same (model_label, name) must fail
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                SavedView.objects.create(owner=None, model_label="shop.order", name="Unpaid")

        # Owned views with the same name for distinct users are still allowed
        User = get_user_model()
        alice = User.objects.create_user(username="sv_alice", password="x")
        bob = User.objects.create_user(username="sv_bob", password="x")

        SavedView.objects.create(owner=alice, model_label="shop.order", name="Unpaid")
        SavedView.objects.create(owner=bob, model_label="shop.order", name="Unpaid")

        # Duplicate for the same owner still fails
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                SavedView.objects.create(owner=alice, model_label="shop.order", name="Unpaid")

    @pytest.mark.skipif(
        getattr(django_settings, "MIGRATIONS_DISABLED", False),
        reason="MIGRATION_MODULES disabled on non-SQLite database matrix jobs",
    )
    @pytest.mark.django_db
    def test_no_pending_migrations_for_vantage(self):
        out = io.StringIO()
        call_command("makemigrations", "vantage", check=True, dry_run=True, stdout=out)


# ── 4. Unified Housekeeping Command (vantage_cleanup) ────────────────────────


@pytest.mark.django_db
class TestVantageCleanupCommand:
    def _seed_records(self):
        now = timezone.now()
        old = now - dt.timedelta(days=120)
        recent = now - dt.timedelta(days=1)

        User = get_user_model()
        user = User.objects.create_user(username="cleanup_user", password="x")

        # Jobs: 1 old terminal, 1 old running (must keep), 1 recent terminal (must keep)
        old_job = VantageJob.objects.create(
            resource_key="shop.order",
            action_name="archive",
            status=VantageJob.Status.SUCCEEDED,
        )
        VantageJob.objects.filter(pk=old_job.pk).update(created_at=old)

        stuck_job = VantageJob.objects.create(
            resource_key="shop.order",
            action_name="archive",
            status=VantageJob.Status.RUNNING,
        )
        VantageJob.objects.filter(pk=stuck_job.pk).update(created_at=old)

        fresh_job = VantageJob.objects.create(
            resource_key="shop.order",
            action_name="archive",
            status=VantageJob.Status.SUCCEEDED,
        )
        VantageJob.objects.filter(pk=fresh_job.pk).update(created_at=recent)

        # Undo entries: 1 expired, 1 active
        expired_undo = UndoEntry.objects.create(
            token_hash="a" * 64,
            user=user,
            session_nonce="nonce-1",
            resource_key="shop.order",
            verb="change",
            summary="updated order",
            payload="{}",
            expires_at=now - dt.timedelta(minutes=5),
        )
        active_undo = UndoEntry.objects.create(
            token_hash="b" * 64,
            user=user,
            session_nonce="nonce-2",
            resource_key="shop.order",
            verb="change",
            summary="updated order",
            payload="{}",
            expires_at=now + dt.timedelta(hours=1),
        )

        # Webhooks: 1 old succeeded, 1 old retrying (must keep)
        hook = Webhook.objects.create(name="H", url="https://example.com/hook", secret="s")
        old_del = WebhookDelivery.objects.create(
            webhook=hook,
            event="record.updated",
            payload={},
            status=WebhookDelivery.Status.SUCCEEDED,
        )
        WebhookDelivery.objects.filter(pk=old_del.pk).update(created_at=old)

        pending_del = WebhookDelivery.objects.create(
            webhook=hook,
            event="record.updated",
            payload={},
            status=WebhookDelivery.Status.RETRYING,
        )
        WebhookDelivery.objects.filter(pk=pending_del.pk).update(created_at=old)

        # Reports: 1 old sent, 1 recent sent
        view = SavedView.objects.create(owner=user, model_label="shop.order", name="R")
        sub = ReportSubscription.objects.create(
            view=view,
            user=user,
            recipients=["a@example.com"],
        )
        old_run = ReportRun.objects.create(
            subscription=sub,
            status=ReportRun.Status.SENT,
        )
        ReportRun.objects.filter(pk=old_run.pk).update(created_at=old)

        fresh_run = ReportRun.objects.create(
            subscription=sub,
            status=ReportRun.Status.SENT,
        )
        ReportRun.objects.filter(pk=fresh_run.pk).update(created_at=recent)

        # Agent runs: 1 old, 1 recent
        agent = AgentIdentity.objects.create(
            name="cleanup-bot",
            token_prefix="vta_1234",
            token_hash="hash-cleanup-bot",
            user=user,
        )
        old_arun = AgentRun.objects.create(identity=agent, run_key="old-run")
        AgentRun.objects.filter(pk=old_arun.pk).update(started_at=old, last_seen_at=old)

        fresh_arun = AgentRun.objects.create(identity=agent, run_key="fresh-run")
        AgentRun.objects.filter(pk=fresh_arun.pk).update(started_at=recent, last_seen_at=recent)

        return {
            "old_job": old_job,
            "stuck_job": stuck_job,
            "fresh_job": fresh_job,
            "expired_undo": expired_undo,
            "active_undo": active_undo,
            "old_del": old_del,
            "pending_del": pending_del,
            "old_run": old_run,
            "fresh_run": fresh_run,
            "old_arun": old_arun,
            "fresh_arun": fresh_arun,
        }

    def test_dry_run_counts_without_deleting(self):
        self._seed_records()
        out = io.StringIO()
        call_command("vantage_cleanup", dry_run=True, stdout=out)
        output = out.getvalue()

        assert "Would remove 1 finished job." in output
        assert "Would remove 1 expired undo entry." in output
        assert "Would remove 1 old webhook delivery." in output
        assert "Would remove 1 old report run." in output
        assert "Would remove 1 old agent run." in output
        assert "Dry run complete: 5 rows would be removed." in output

        # Nothing deleted
        assert VantageJob.objects.count() == 3
        assert UndoEntry.objects.count() == 2
        assert WebhookDelivery.objects.count() == 2
        assert ReportRun.objects.count() == 2
        assert AgentRun.objects.count() == 2

    def test_live_run_deletes_only_eligible_rows(self):
        rows = self._seed_records()
        out = io.StringIO()
        call_command("vantage_cleanup", stdout=out)
        output = out.getvalue()

        assert "Cleanup complete: 5 rows removed." in output

        assert not VantageJob.objects.filter(pk=rows["old_job"].pk).exists()
        assert VantageJob.objects.filter(pk=rows["stuck_job"].pk).exists()
        assert VantageJob.objects.filter(pk=rows["fresh_job"].pk).exists()

        assert not UndoEntry.objects.filter(pk=rows["expired_undo"].pk).exists()
        assert UndoEntry.objects.filter(pk=rows["active_undo"].pk).exists()

        assert not WebhookDelivery.objects.filter(pk=rows["old_del"].pk).exists()
        assert WebhookDelivery.objects.filter(pk=rows["pending_del"].pk).exists()

        assert not ReportRun.objects.filter(pk=rows["old_run"].pk).exists()
        assert ReportRun.objects.filter(pk=rows["fresh_run"].pk).exists()

        assert not AgentRun.objects.filter(pk=rows["old_arun"].pk).exists()
        assert AgentRun.objects.filter(pk=rows["fresh_arun"].pk).exists()

    def test_only_flag_and_days_override(self):
        rows = self._seed_records()
        out = io.StringIO()
        call_command("vantage_cleanup", only=["jobs,undo"], days=10, stdout=out)

        assert not VantageJob.objects.filter(pk=rows["old_job"].pk).exists()
        assert not UndoEntry.objects.filter(pk=rows["expired_undo"].pk).exists()
        # Untouched targets remain intact
        assert WebhookDelivery.objects.filter(pk=rows["old_del"].pk).exists()
        assert ReportRun.objects.filter(pk=rows["old_run"].pk).exists()
        assert AgentRun.objects.filter(pk=rows["old_arun"].pk).exists()

    def test_invalid_arguments_raise_command_error(self):
        with pytest.raises(CommandError):
            call_command("vantage_cleanup", days=0)
        with pytest.raises(CommandError):
            call_command("vantage_cleanup", only=["nonexistent"])

    def test_fail_soft_per_target(self):
        rows = self._seed_records()
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("vantage.jobs.sweep", side_effect=RuntimeError("db hiccup")):
            call_command("vantage_cleanup", stdout=out, stderr=err)

        assert "jobs: skipped (db hiccup)" in err.getvalue()
        # Remaining targets still ran
        assert not UndoEntry.objects.filter(pk=rows["expired_undo"].pk).exists()
        assert not WebhookDelivery.objects.filter(pk=rows["old_del"].pk).exists()
        assert not ReportRun.objects.filter(pk=rows["old_run"].pk).exists()
        assert not AgentRun.objects.filter(pk=rows["old_arun"].pk).exists()


# ── 5. Docs Sync ─────────────────────────────────────────────────────────────


class TestDocsSync:
    def test_readme_mentions_nh3_and_current_release(self):
        text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        assert "Django is the only runtime dependency." not in text
        assert "`nh3`" in text
        assert "have all shipped since the last published release" not in text

    def test_faq_updated(self):
        text = (REPO_ROOT / "docs" / "faq.md").read_text(encoding="utf-8")
        assert "21 tables" in text
        assert "Several features are declared but not wired up." not in text
        assert "no bulk-action, saved-view or import/export endpoints yet" not in text

    def test_roadmap_and_changelog_updated(self):
        roadmap = (REPO_ROOT / "docs" / "roadmap.md").read_text(encoding="utf-8")
        assert "## In the next release" not in roadmap
        assert "0.3.0b1" in roadmap

        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert "One authenticator per person, TOTP only." not in changelog
