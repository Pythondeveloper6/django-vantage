"""Tests for VANTAGE['USE_BUNDLES'], pre-built core bundles, and prepopulated_fields adoption."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest
from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from django.urls import reverse

from tests.testapp.models import Author, Post
from vantage import adopt
from vantage.conf import vantage_settings
from vantage.contrib import django_admin
from vantage.sites import VantageSite

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def staff_client(db, client):
    user = User.objects.create_user(
        "bundle_admin",
        "bundle_admin@example.com",
        "x",
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(user)
    return client


@pytest.fixture
def clean_adoptions():
    django_admin.reset()
    yield
    django_admin.reset()


class TestUseBundlesSetting:
    def test_defaults_to_false(self):
        assert vantage_settings.USE_BUNDLES is False

    @override_settings(VANTAGE={"USE_BUNDLES": "yes"})
    def test_rejects_non_boolean(self):
        with pytest.raises(ImproperlyConfigured, match="USE_BUNDLES"):
            _ = vantage_settings.USE_BUNDLES

    def test_default_renders_individual_assets(self, staff_client):
        resp = staff_client.get(reverse("vantage:dashboard"))
        assert resp.status_code == 200
        html = resp.content.decode()

        assert "vantage/bundles/vantage-core.css" not in html
        assert "vantage/bundles/vantage-core.js" not in html

        for asset in (
            "vantage/vantage.css",
            "vantage/vantage-audit.css",
            "vantage/vantage-auth.css",
            "vantage/vantage-sensitive.css",
            "vantage/vantage-mobile.css",
            "vantage/vantage.js",
            "vantage/vantage-lightbox.js",
            "vantage/vantage-i18n-fallback.js",
        ):
            assert asset in html

    @override_settings(VANTAGE={"USE_BUNDLES": True})
    def test_use_bundles_renders_core_bundles_without_duplicating_bundled_files(self, staff_client):
        resp = staff_client.get(reverse("vantage:dashboard"))
        assert resp.status_code == 200
        html = resp.content.decode()

        assert "vantage/bundles/vantage-core.css" in html
        assert "vantage/bundles/vantage-core.js" in html

        # Non-bundled core/auxiliary assets remain present.
        assert "vantage/vantage-sensitive.css" in html
        assert "vantage/vantage-lightbox.js" in html
        assert "vantage/vantage-i18n-fallback.js" in html

        # Bundled individual files are not emitted in base.html.
        for replaced in (
            "vantage/vantage.css",
            "vantage/vantage-audit.css",
            "vantage/vantage-auth.css",
            "vantage/vantage-mobile.css",
            "vantage/vantage.js",
        ):
            assert replaced not in html


class TestPrebuiltBundles:
    def test_default_check_passes(self):
        script = ROOT / "scripts" / "build_bundles.py"
        result = subprocess.run(
            [sys.executable, str(script), "--check"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr or result.stdout

    def test_bundles_are_discoverable_by_staticfiles(self):
        for rel in ("vantage/bundles/vantage-core.css", "vantage/bundles/vantage-core.js"):
            found = finders.find(rel)
            assert found is not None and Path(found).is_file()


class TestPrepopulatedFieldsAdoption:
    def test_panel_from_admin_translates_prepopulated_fields(self, clean_adoptions):
        class PostAdmin(admin.ModelAdmin):
            prepopulated_fields = {"slug": ["title", "summary"]}

        adoption = django_admin.panel_from_admin(Post, PostAdmin)
        assert adoption.panel_class.prepopulated_fields == {"slug": ("title", "summary")}
        assert not any("prepopulated_fields" in item for item in adoption.unmapped)

    def test_panel_from_admin_omits_undeclared_prepopulated_fields(self, clean_adoptions):
        class PlainAuthorAdmin(admin.ModelAdmin):
            list_display = ("name",)

        adoption = django_admin.panel_from_admin(Author, PlainAuthorAdmin)
        assert "prepopulated_fields" not in vars(adoption.panel_class)

    def test_adopt_admin_site_preserves_prepopulated_fields(self, clean_adoptions):
        class PostAdmin(admin.ModelAdmin):
            prepopulated_fields = {"slug": ("title",)}

        django_site = admin.AdminSite(name="adopt_prepop_test")
        django_site.register(Post, PostAdmin)

        vantage_site = VantageSite(name="adopt_prepop_vantage")
        adoptions = django_admin.adopt_admin_site(vantage_site, admin_site=django_site)
        assert len(adoptions) == 1

        panel = vantage_site.get_panel(Post)
        assert panel.get_prepopulated_fields() == {"slug": ("title",)}

    def test_build_report_and_render_app_module_translate_prepopulated_fields(
        self, clean_adoptions
    ):
        class PostAdmin(admin.ModelAdmin):
            list_display = ("title", "slug")
            prepopulated_fields = {"slug": ("title",)}

        django_site = admin.AdminSite(name="adopt_report_prepop")
        django_site.register(Post, PostAdmin)

        reports = adopt.build_report(django_site)
        assert len(reports) == 1
        post_report = reports[0]

        prepop_items = [item for item in post_report.items if item.attr == "prepopulated_fields"]
        assert len(prepop_items) == 1
        assert prepop_items[0].status == adopt.TRANSLATED
        assert prepop_items[0].equivalent == "ModelPanel.prepopulated_fields"

        source = adopt.render_app_module("testapp", reports)
        ast.parse(source)
        assert 'prepopulated_fields = {"slug": ["title"]}' in source
        assert "TODO(vantage_adopt) prepopulated_fields" not in source
