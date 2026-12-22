"""``VANTAGE["ALLOWED_IPS"]`` and ending someone's sessions."""

import pytest
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import Client, RequestFactory, override_settings

from vantage.actions import resolve_actions
from vantage.conf import vantage_settings
from vantage.middleware import PanelSecurityMiddleware
from vantage.panels import ModelPanel
from vantage.staffsessions import revoke_user_sessions


def _allowed(ip, **conf):
    request = RequestFactory().get("/", REMOTE_ADDR=ip)
    with override_settings(VANTAGE=conf):
        vantage_settings.reset()
        try:
            return PanelSecurityMiddleware.ip_allowed(request)
        finally:
            vantage_settings.reset()


def test_no_allowlist_lets_everyone_in():
    assert _allowed("203.0.113.9") is True


def test_allowlist_matches_networks_and_single_addresses():
    conf = {"ALLOWED_IPS": ["10.0.0.0/8", "203.0.113.7", "2001:db8::/32"]}
    assert _allowed("10.4.5.6", **conf)
    assert _allowed("203.0.113.7", **conf)
    assert _allowed("2001:db8::1", **conf)
    assert not _allowed("203.0.113.8", **conf)
    assert not _allowed("192.168.1.1", **conf)


def test_unreadable_address_is_refused_when_an_allowlist_is_set():
    assert not _allowed("", ALLOWED_IPS=["10.0.0.0/8"])


def test_forwarded_header_is_used_only_when_configured():
    request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="8.8.8.8")
    conf = {"ALLOWED_IPS": ["10.0.0.0/8"]}
    with override_settings(VANTAGE=conf):
        vantage_settings.reset()
        assert PanelSecurityMiddleware.ip_allowed(request)  # REMOTE_ADDR only: spoofing is moot
    with override_settings(VANTAGE={**conf, "LOGIN_THROTTLE_IP_HEADER": "HTTP_X_FORWARDED_FOR"}):
        vantage_settings.reset()
        assert not PanelSecurityMiddleware.ip_allowed(request)
    vantage_settings.reset()


def test_bad_allowlist_is_rejected():
    with override_settings(VANTAGE={"ALLOWED_IPS": ["not-an-ip"]}):
        vantage_settings.reset()
        with pytest.raises(ImproperlyConfigured, match="ALLOWED_IPS"):
            vantage_settings.ALLOWED_IPS  # noqa: B018
    vantage_settings.reset()


def _sign_in(username):
    user = User.objects.create_user(username, f"{username}@example.com", "x")
    client = Client()
    client.force_login(user)
    return user, client


@pytest.mark.django_db
def test_revoking_ends_only_that_users_sessions():
    ada, ada_client = _sign_in("ada")
    bob, _ = _sign_in("bob")
    assert Session.objects.count() == 2
    assert revoke_user_sessions([ada.pk]) == 1
    remaining = [s.get_decoded()["_auth_user_id"] for s in Session.objects.all()]
    assert remaining == [str(bob.pk)]
    assert ada_client.get("/").status_code != 500  # no session left; just not signed in


@pytest.mark.django_db
def test_the_current_session_can_be_kept():
    ada, ada_client = _sign_in("ada")
    key = ada_client.session.session_key
    assert revoke_user_sessions([ada.pk], keep_key=key) == 0


@pytest.mark.django_db
def test_management_command_and_unknown_user():
    _sign_in("ada")
    call_command("vantage_revoke_sessions", "ada")
    assert Session.objects.count() == 0
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("vantage_revoke_sessions", "nobody")


@pytest.mark.django_db
def test_action_refuses_models_that_are_not_users():
    from tests.testapp.models import Post

    class P(ModelPanel):
        actions = ["revoke_sessions"]

    panel = P(Post)
    act = next(a for a in resolve_actions(panel) if a.name == "revoke_sessions")
    result = act.func(panel, RequestFactory().post("/"), Post.objects.none())
    assert result.level == "error"
