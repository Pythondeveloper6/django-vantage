"""Regression tests for the 0.3.0b2 security-audit fixes.

One class per fixed module; each asserts the behaviour that was wrong.
"""

from __future__ import annotations

import gzip
import inspect
from io import BytesIO

import pytest
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404, HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.test import RequestFactory

from tests.testapp.models import Author, TntOrg, TntWidget
from vantage import (
    agents,
    agentundo,
    breakglass,
    fieldperms,
    mcp,
    media,
    middleware,
    registry,
    richtext,
    security,
    tenancy,
    twofactor,
)
from vantage.models import ElevatedAccess


class StrictCsrf(CsrfViewMiddleware):
    """A project's own CSRF middleware: refuses everything, visibly."""

    def process_view(self, request, callback, callback_args, callback_kwargs):
        return HttpResponse("strict", status=403)


class TestRegistry:
    @pytest.mark.parametrize(
        "label", ["vantage.elevatedaccess", "vantage.navconfiguration", "vantage.dashboardlayout"]
    )
    def test_internal_models_are_excluded(self, label):
        assert label in registry.DEFAULT_EXCLUDE


class TestCsrf:
    def test_none_when_no_csrf_middleware_is_installed(self, settings):
        settings.MIDDLEWARE = ["django.middleware.common.CommonMiddleware"]
        assert agents.csrf_response(RequestFactory().post("/")) is None

    def test_a_subclass_is_the_one_that_runs(self, settings):
        settings.MIDDLEWARE = ["tests.test_security_audit_fixes.StrictCsrf"]
        response = agents.csrf_response(RequestFactory().post("/"))
        assert response is not None and response.status_code == 403
        assert response.content == b"strict"

    def test_stock_middleware_still_rejects_a_post_without_a_token(self, settings):
        settings.MIDDLEWARE = ["django.middleware.csrf.CsrfViewMiddleware"]
        response = agents.csrf_response(RequestFactory().post("/"))
        assert response is not None and response.status_code == 403


@pytest.mark.django_db
class TestAgentBearerForgetsFieldRules:
    def test_forget_is_called_with_the_tenant_reset(self, monkeypatch):
        source = inspect.getsource(agents.authenticate_bearer)
        assert "fieldperms.forget(request)" in source


class TestTenancyFailClosed:
    def test_a_bad_tenant_model_keeps_tenancy_on_and_denies(self, settings):
        settings.VANTAGE = {"TENANT_MODEL": "testapp.NopeNotAModel"}
        assert tenancy.enabled() is True
        assert tenancy.tenant_model() is None
        assert tenancy.scope_for(TntWidget).kind is tenancy.ScopeKind.UNRESOLVED

    @pytest.mark.django_db
    def test_queries_are_empty_and_writes_refused(self, settings):
        settings.VANTAGE = {"TENANT_MODEL": "testapp.NopeNotAModel"}
        TntWidget.objects.all()  # the manager itself is not scoped; scope_queryset is
        assert not tenancy.scope_queryset(
            TntWidget.objects.all(), RequestFactory().get("/")
        ).exists()
        with pytest.raises(tenancy.TenantRequired):
            tenancy.enforce(RequestFactory().get("/"), TntWidget())

    def test_unscoped_allow_does_not_reopen_a_bad_tenant_model(self, settings):
        settings.VANTAGE = {"TENANT_MODEL": "testapp.NopeNotAModel", "TENANT_UNSCOPED": "allow"}
        with pytest.raises(tenancy.TenantRequired):
            tenancy.enforce(RequestFactory().get("/"), TntWidget())

    def test_off_means_off(self, settings):
        settings.VANTAGE = {"TENANT_MODEL": None}
        assert tenancy.enabled() is False


@pytest.mark.django_db
class TestSubdomainResolver:
    @staticmethod
    def resolve(settings, host):
        settings.VANTAGE = {"TENANT_MODEL": "testapp.TntOrg"}
        settings.ALLOWED_HOSTS = ["*"]
        request = RequestFactory().get("/", HTTP_HOST=host)
        return tenancy.SubdomainResolver().resolve(request)

    @pytest.mark.parametrize(
        "host",
        [
            "example.com",
            "localhost",
            "localhost:8000",
            "example.com:8000",
            "127.0.0.1",
            "[::1]:8000",
            "[::1]",
            "10.0.0.1:80",
        ],
    )
    def test_apex_and_ip_hosts_are_not_tenants(self, settings, host):
        TntOrg.objects.create(name="Example", slug="example")
        TntOrg.objects.create(name="Local", slug="localhost")
        TntOrg.objects.create(name="Ip", slug="127")
        assert self.resolve(settings, host) is None

    def test_a_real_subdomain_resolves_with_or_without_a_port(self, settings):
        acme = TntOrg.objects.create(name="Acme", slug="acme")
        assert self.resolve(settings, "acme.example.com") == acme
        assert self.resolve(settings, "acme.example.com:8000") == acme

    def test_ignored_labels_are_not_tenants(self, settings):
        TntOrg.objects.create(name="W", slug="www")
        assert self.resolve(settings, "www.example.com") is None


@pytest.mark.django_db
class TestFieldPermissions:
    def _rules(self, user, model, gid_rules, grants):
        ct = ContentType.objects.get_for_model(model, for_concrete_model=False).pk
        return fieldperms._UserRules(
            user=user, stored={ct: gid_rules}, names=None, _grants={ct: grants}
        )

    def test_unrelated_permissions_cannot_lift_a_hidden_field(self):
        user = User.objects.create_user("u")
        rules = self._rules(
            user,
            Author,
            {1: {"name": "hidden"}, 2: {}},
            {1: {"view_author"}, 2: {"export_author", "delete_author", "change_status"}},
        )
        access = fieldperms.resolve(user, Author, rules=rules)
        assert "name" in access.hidden

    def test_a_real_view_grant_with_no_rule_still_lifts_it(self):
        user = User.objects.create_user("u")
        rules = self._rules(
            user,
            Author,
            {1: {"name": "hidden"}},
            {1: {"view_author"}, 2: {"view_author"}},
        )
        assert "name" not in fieldperms.resolve(user, Author, rules=rules).hidden

    def test_a_delete_grant_does_not_lift_readonly(self):
        user = User.objects.create_user("u")
        rules = self._rules(
            user,
            Author,
            {1: {"name": "readonly"}},
            {1: {"change_author"}, 2: {"delete_author"}},
        )
        assert "name" in fieldperms.resolve(user, Author, rules=rules).readonly

    def test_the_request_cache_is_keyed_on_user_and_agent(self):
        request = RequestFactory().get("/")
        request.user = User.objects.create_user("a")
        fieldperms.access(request, Author)
        first = set(getattr(request, fieldperms._ACCESS_ATTR))
        request.user = User.objects.create_user("b")
        fieldperms.access(request, Author)
        keys = set(getattr(request, fieldperms._ACCESS_ATTR))
        assert len(keys) == len(first) + 1
        assert all(isinstance(k, tuple) and k[0] == "testapp.author" for k in keys)


class TestMiddleware:
    def test_surface_for_api_export(self):
        request = RequestFactory().get("/")
        request.resolver_match = type("M", (), {"url_name": "api-export"})()
        assert middleware.surface_for(request) == "export"

    def test_every_file_in_a_repeated_part_is_inspected(self):
        body = RequestFactory().post(
            "/",
            data={
                "f": [
                    SimpleUploadedFile("ok.txt", b"hello"),
                    SimpleUploadedFile("evil.html", b"<html><script>1</script>"),
                ]
            },
        )
        instance = middleware.PanelSecurityMiddleware(lambda r: HttpResponse())
        response = instance.check_uploads(body)
        assert response is not None and response.status_code == 400


class TestMarkupSniffing:
    @pytest.mark.parametrize(
        "head",
        [
            b"\xef\xbb\xbf<svg xmlns='http://www.w3.org/2000/svg'/>",
            b"<?xml version='1.0'?>\n<!-- hi -->\n<svg/>",
            b"<!-- a --><!DOCTYPE svg PUBLIC 'x' 'y'><svg/>",
            "<svg/>".encode("utf-16"),
            "<svg/>".encode("utf-32"),
        ],
    )
    def test_svg_is_seen_through_wrappers(self, head):
        assert security.sniff(head) == "image/svg+xml"
        assert media.sniff(head) == "image/svg+xml"

    @pytest.mark.parametrize(
        "head",
        [
            b"\xef\xbb\xbf<html><body>",
            b"<!-- x --><!DOCTYPE html><html>",
            b"<?xml version='1.0'?><!--c--><html>",
            "<html>".encode("utf-16"),
        ],
    )
    def test_html_is_seen_through_wrappers(self, head):
        assert security.sniff(head) == "text/html"
        assert media.sniff(head) == "text/html"

    def test_plain_text_is_not_markup(self):
        assert security.sniff(b"just,a,csv\n1,2,3") is None
        assert media.sniff(b"just,a,csv\n1,2,3") is None


class TestSvgHazards:
    SVG = b"<svg xmlns='http://www.w3.org/2000/svg'>%s</svg>"

    @pytest.mark.parametrize(
        "body",
        [
            b"<a href='data:text/javascript,alert(1)'/>",
            b"<a href='data:application/ecmascript,alert(1)'/>",
            b"<a href='d a t a:text/html,<b>'/>",
            b"<?xml-stylesheet href='x.xsl'?>",
        ],
    )
    def test_refused(self, body):
        assert security.markup_hazard(self.SVG % body)

    def test_svgz_is_decompressed_before_scanning(self):
        payload = gzip.compress(self.SVG % b"<script>alert(1)</script>")
        assert security.markup_hazard(payload) == "a <script> element"

    def test_a_decompression_bomb_is_refused_not_inflated(self, settings):
        settings.VANTAGE = {"UPLOAD_MAX_BYTES": 1024}
        bomb = gzip.compress(b"<svg>" + b" " * 1_000_000)
        assert "larger than the upload limit" in security.markup_hazard(bomb)

    def test_inspect_upload_scans_svgz(self):
        upload = SimpleUploadedFile(
            "logo.svgz", gzip.compress(self.SVG % b"<script>alert(1)</script>")
        )
        assert any("script" in p for p in security.inspect_upload(upload))

    def test_a_clean_svgz_passes_the_hazard_scan(self):
        assert security.markup_hazard(gzip.compress(self.SVG % b"<path d='M0 0'/>")) is None

    def test_media_scans_svgz_when_opted_in(self):
        assert ".svgz" in media._MARKUP_SUFFIXES


@pytest.mark.skipif(not media.has_pillow(), reason="Pillow is not installed")
class TestThumbnailFormat:
    def test_non_webp_bytes_match_the_png_name(self, monkeypatch):
        from PIL import Image

        monkeypatch.setattr(media, "_webp_supported", lambda: False)
        buffer = BytesIO()
        Image.new("RGB", (40, 40), "red").save(buffer, "PNG")
        out = media._encode(buffer.getvalue(), 16)
        assert out is not None and out.startswith(b"\x89PNG")


@pytest.mark.django_db
class TestApi:
    def test_record_lookup_maps_only_a_bad_pk_to_404(self, monkeypatch):
        from vantage import api, formviews

        def bad_pk(*args, **kwargs):
            raise ValueError("invalid literal")

        monkeypatch.setattr(formviews, "get_record", bad_pk)
        view = api.RecordDetailView()
        view.kwargs = {"pk": "x"}
        view.panel = view.permissions = None
        with pytest.raises(Http404):
            view._record(RequestFactory().get("/"), "view")

    def test_dispatch_does_not_swallow_value_errors(self):
        from vantage import api

        class Boom(api.ApiView):
            def authenticate(self, request):
                pass

            def resolve(self, request, *args, **kwargs):
                pass

            def get(self, request, *args, **kwargs):
                raise ValueError("a bug in a hook")

        with pytest.raises(ValueError):
            Boom().dispatch(RequestFactory().get("/"))

    def test_put_multipart_uploads_are_screened(self):
        from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

        from vantage import api

        body = encode_multipart(
            BOUNDARY,
            {"fields": "{}", "file": SimpleUploadedFile("evil.html", b"<html><script>1</script>")},
        )
        request = RequestFactory().put("/", body, content_type=MULTIPART_CONTENT)
        with pytest.raises(api.BadRequest):
            api.WriteBody._parse_multipart(request)

    def test_put_multipart_clean_upload_passes(self):
        from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

        from vantage import api

        body = encode_multipart(
            BOUNDARY, {"fields": "{}", "file": SimpleUploadedFile("a.txt", b"hello")}
        )
        request = RequestFactory().put("/", body, content_type=MULTIPART_CONTENT)
        _data, files = api.WriteBody._parse_multipart(request)
        assert "file" in files

    def test_list_rows_use_the_permission_aware_label(self, monkeypatch):
        from vantage import serialize

        class P:
            site = None

            def get_sensitive_fields(self):
                return set()

        author = Author(pk=1, name="secret")
        row = serialize.row(P(), author, [], label="redacted")
        assert row["display"] == "redacted"


class TestImportView:
    def test_requires_only_view_up_front(self):
        from vantage import apiio

        assert apiio.ImportView().required_action(RequestFactory().post("/")) == "view"


class TestMcp:
    def test_origin_scheme_must_match(self):
        request = RequestFactory().post("/", HTTP_ORIGIN="http://testserver")
        assert mcp.origin_allowed(request) is True
        secure = RequestFactory().post("/", secure=True, HTTP_ORIGIN="http://testserver")
        assert mcp.origin_allowed(secure) is False

    def test_notifications_spend_rate_budget(self, monkeypatch):
        calls = []
        monkeypatch.setattr(agents, "check_rate", lambda base: calls.append(base))
        server = mcp.McpServer(site=None, base=object())
        result = server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert result is None
        assert len(calls) == 1

    def test_a_rate_limited_notification_is_dropped_quietly(self, monkeypatch):
        from vantage.api import RateLimited

        def limited(base):
            raise RateLimited(3)

        monkeypatch.setattr(agents, "check_rate", limited)
        server = mcp.McpServer(site=None, base=object())
        assert server.handle({"jsonrpc": "2.0", "method": "notifications/x"}) is None

    def test_internal_calls_run_in_the_tenant_context(self):
        source = inspect.getsource(mcp.McpServer._call)
        assert "tenancy.bind(request, tenancy.current(base))" in source
        assert "tenancy.tenant_context(request)" in source


class TestAgentUndo:
    def test_request_is_optional_and_accepted(self):
        for fn in (agentundo.undo_run, agents.undo_run):
            parameter = inspect.signature(fn).parameters["request"]
            assert parameter.default is None


class TestTwoFactorWindows:
    def test_login_and_enrolment_windows_are_distinct(self):
        assert twofactor.LOGIN_PENDING_SECONDS == 300
        assert twofactor.ENROLMENT_PENDING_SECONDS == 600


@pytest.mark.django_db
class TestTwoFactorReset:
    def test_reset_is_atomic_and_still_works(self):
        user = User.objects.create_user("t")
        admin = User.objects.create_superuser("root", "r@example.com", None)
        request = RequestFactory().get("/")
        request.user = admin
        request.session = {}
        assert twofactor.reset(request, user) == 0
        assert "transaction.atomic()" in inspect.getsource(twofactor.reset)


@pytest.mark.django_db
class TestBreakGlass:
    def _pending(self):
        group = Group.objects.create(name="Order admins")
        group.permissions.add(Permission.objects.get(codename="view_order"))
        staff = User.objects.create_user("ada", is_staff=True)
        request = RequestFactory().get("/")
        request.user = staff
        request.session = {}
        pending = breakglass.request_elevation(
            request, role=group, minutes=5, reason="Incident 42: refund stuck orders"
        )
        admin = User.objects.create_superuser("root", "r@example.com", None)
        approver = RequestFactory().get("/")
        approver.user = admin
        approver.session = {}
        return pending, approver

    def test_a_request_can_only_be_approved_once(self):
        pending, approver = self._pending()
        stale = ElevatedAccess.objects.get(pk=pending.pk)  # a second approver's copy
        breakglass.approve(approver, pending)
        audited = ElevatedAccess.objects.get(pk=pending.pk).granted_at
        with pytest.raises(Exception, match="already been decided"):
            breakglass.approve(approver, stale)
        assert ElevatedAccess.objects.get(pk=pending.pk).granted_at == audited

    def test_a_withdrawn_request_cannot_be_approved(self):
        pending, approver = self._pending()
        copy = ElevatedAccess.objects.get(pk=pending.pk)
        breakglass.revoke(approver, pending)
        with pytest.raises(Exception, match="already been decided"):
            breakglass.approve(approver, copy)
        assert ElevatedAccess.objects.get(pk=pending.pk).granted_at is None

    def test_note_use_merges_with_what_is_stored(self):
        pending, approver = self._pending()
        breakglass.approve(approver, pending)
        ElevatedAccess.objects.filter(pk=pending.pk).update(used=["testapp.other"])
        pending.refresh_from_db()
        ElevatedAccess.objects.filter(pk=pending.pk).update(used=["testapp.other", "testapp.x"])
        stale = ElevatedAccess.objects.get(pk=pending.pk)
        stale.used = ["testapp.other"]  # what this request last saw
        answer = type("A", (), {"grants": [stale], "sources": {"testapp.view_order": [stale.pk]}})()
        request = RequestFactory().get("/")
        request.user = approver.user
        breakglass._note_use(request, answer, "testapp.view_order")
        used = ElevatedAccess.objects.get(pk=pending.pk).used
        assert set(used) == {"testapp.other", "testapp.x", "testapp.view_order"}


class TestRichText:
    def test_a_user_supplied_rel_never_survives(self):
        out = richtext.sanitize_html('<a href="https://x.example" rel="opener">x</a>')
        assert 'rel="opener"' not in out
        assert "noopener" in out

    def test_global_rel_is_not_allowed_through_the_wildcard(self):
        cleaner = richtext._cleaner(
            frozenset({"a"}), (("*", frozenset({"rel", "class"})),), frozenset({"https"})
        )
        cleaned = cleaner.clean('<a href="https://x.example" rel="opener">x</a>')
        assert 'rel="opener"' not in cleaned
        assert "noopener" in cleaned
