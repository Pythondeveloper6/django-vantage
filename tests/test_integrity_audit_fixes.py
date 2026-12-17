"""Regression tests for the integrity audit fixes (webhooks, jobs, undo, inline, importer)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import User
from django.db import models

from vantage import inlines, jobs, undo, webhooks
from vantage.actions import ActionResult
from vantage.inline import BadRequest, InlineWriteView
from vantage.models import UndoEntry, Webhook, WebhookDelivery

# ── webhooks ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestWebhookSecret:
    def test_new_secret_fits_the_column_once_sealed(self):
        hook = Webhook.objects.create(name="A", url="https://hooks.example.com/in")
        webhooks.set_secret(hook, webhooks.new_secret())
        hook.refresh_from_db()
        max_length = Webhook._meta.get_field("secret").max_length
        assert len(hook.secret) <= max_length

    def test_the_secret_is_sealed_at_rest_and_round_trips(self):
        hook = Webhook.objects.create(name="A", url="https://hooks.example.com/in")
        plain = webhooks.new_secret()
        webhooks.set_secret(hook, plain)
        hook.refresh_from_db()
        assert hook.secret != plain
        assert plain not in hook.secret
        assert webhooks.reveal_secret(hook) == plain

    def test_legacy_plaintext_is_still_read(self):
        hook = Webhook.objects.create(name="A", url="https://x.example.com", secret="s3cret")
        assert webhooks.reveal_secret(hook) == "s3cret"

    def test_a_sealed_value_copied_to_another_row_is_refused(self):
        one = Webhook.objects.create(name="A", url="https://x.example.com")
        two = Webhook.objects.create(name="B", url="https://y.example.com")
        webhooks.set_secret(one, "abc")
        two.secret = one.secret
        assert webhooks.reveal_secret(two) == ""

    def test_the_request_is_signed_with_the_opened_secret(self):
        hook = Webhook.objects.create(name="A", url="https://x.example.com")
        webhooks.set_secret(hook, "topsecret")
        delivery = WebhookDelivery.objects.create(webhook=hook, event="test", payload={})
        body, headers = webhooks._request_for(delivery)
        stamp = headers["X-Vantage-Timestamp"]
        assert headers["X-Vantage-Signature"] == webhooks.sign("topsecret", stamp, body)


@pytest.mark.django_db
def test_a_uuid_primary_key_serialises_in_the_test_payload(rf, monkeypatch):
    actor = SimpleNamespace(pk=uuid.uuid4(), get_username=lambda: "u")
    request = rf.get("/")
    monkeypatch.setattr("vantage.safety.real_user", lambda _request: actor)
    monkeypatch.setattr(webhooks, "deliver", lambda *a, **kw: None)
    hook = Webhook.objects.create(name="A", url="https://x.example.com")

    delivery = webhooks.send_test(request, hook)

    assert delivery.payload["actor"]["id"] == str(actor.pk)


@pytest.mark.django_db
def test_cron_retries_use_the_full_timeout(monkeypatch):
    hook = Webhook.objects.create(name="A", url="https://x.example.com")
    WebhookDelivery.objects.create(webhook=hook, event="x", payload={}, status="pending")
    calls = []
    monkeypatch.setattr(webhooks, "deliver", lambda pk, **kw: calls.append(kw))
    from datetime import timedelta

    from django.utils import timezone

    WebhookDelivery.objects.update(created_at=timezone.now() - timedelta(days=1))
    webhooks.retry_due()
    assert calls
    assert all(call.get("inline") is False for call in calls)


@pytest.mark.django_db
def test_tenancy_limits_webhook_management_to_cross_tenant_operators(rf, settings, monkeypatch):
    from vantage import tenancy

    admin = User.objects.create_superuser("root", "r@example.com", "x")
    request = rf.get("/")
    request.user = admin
    assert webhooks.may_manage(request)

    monkeypatch.setattr(tenancy, "enabled", lambda: True)
    monkeypatch.setattr(tenancy, "current", lambda request=None: object())
    assert not webhooks.may_manage(request)
    monkeypatch.setattr(tenancy, "current", lambda request=None: tenancy.ALL_TENANTS)
    assert webhooks.may_manage(request)


# ── jobs ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_an_error_result_counts_as_a_chunk_failure():
    value, failure = jobs._attempt(None, lambda: ActionResult("Cannot delete: protected", "error"))
    assert failure == "Cannot delete: protected"
    assert value is None


@pytest.mark.django_db
def test_a_success_result_passes_through():
    result = ActionResult("done")
    value, failure = jobs._attempt(None, lambda: result)
    assert value is result
    assert failure is None


# ── undo ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestUndoRepeat:
    def entry(self, **kw):
        return UndoEntry(resource_key="testapp.author", **kw)

    def test_a_repeat_of_a_failed_redemption_is_not_ok(self):
        entry = self.entry()
        entry.result = undo._FAILED_MARK + "Could not restore."
        repeated = undo._repeat(entry)
        assert repeated.ok is False
        assert repeated.status == 409
        assert repeated.message == "Could not restore."
        assert repeated.already

    def test_a_repeat_of_a_successful_redemption_is_ok(self):
        entry = self.entry()
        entry.result = "Restored."
        repeated = undo._repeat(entry)
        assert repeated.ok and repeated.already and repeated.status == 200


def test_a_model_overriding_delete_is_not_snapshot_safe():
    class Custom(models.Model):
        class Meta:
            app_label = "testapp"

        def delete(self, *args, **kwargs):
            return super().delete(*args, **kwargs)

    plain = SimpleNamespace(unsafe=None, data={Custom: [object()]})
    reason = undo._unsafe_reason(plain)
    assert reason is not None
    assert "overrides delete()" in reason


# ── inline grid ─────────────────────────────────────────────────────────────


def test_a_duplicate_pk_in_a_changeset_is_rejected():
    view = InlineWriteView.__new__(InlineWriteView)
    view.allowed_fields = lambda fields: fields
    payload = {
        "changes": [
            {"pk": 1, "fields": {"name": "a"}},
            {"pk": "1", "fields": {"name": "b"}},
        ]
    }
    with pytest.raises(BadRequest):
        view.read_changes(payload)


def test_distinct_pks_are_accepted():
    view = InlineWriteView.__new__(InlineWriteView)
    view.allowed_fields = lambda fields: fields
    rows = view.read_changes(
        {"changes": [{"pk": 1, "fields": {"a": 1}}, {"pk": 2, "fields": {"a": 2}}]}
    )
    assert [row["pk"] for row in rows] == [1, 2]


# ── inline formsets ─────────────────────────────────────────────────────────


def test_the_child_panel_is_looked_up_on_the_bound_site():
    sentinel = object()

    class FakeSite:
        def is_registered(self, model):
            return True

        def get_panel(self, model):
            return sentinel

    assert inlines._child_panel(models.Model, FakeSite()) is sentinel
