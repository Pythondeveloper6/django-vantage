"""Pluggable import storage and per-site configuration."""

from __future__ import annotations

import time

import pytest
from django.core.files.storage import storages
from django.test import override_settings

from vantage import importer
from vantage.permissions import PanelPermissions
from vantage.sites import VantageSite

MODEL = "testapp.post"


class _User:
    def __init__(self, pk):
        self.pk = pk


class DenyAll(PanelPermissions):
    pass


class AllowAll(PanelPermissions):
    pass


STORAGE_SETTINGS = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "imports": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
}


@pytest.fixture
def memory_storage():
    with override_settings(STORAGES=STORAGE_SETTINGS, VANTAGE={"IMPORT_STORAGE": "imports"}):
        yield storages["imports"]


def _stash(user=None, raw=b"Title\nA\n"):
    return importer.stash_upload(
        user=user or _User(1), model_label=MODEL, filename="a.csv", raw=raw
    )


def _read(token, user=None):
    return importer.read_stash(user=user or _User(1), model_label=MODEL, token=token)


class TestImportStorage:
    def test_stash_read_discard(self, memory_storage):
        token = _stash()
        assert memory_storage.exists(f"vantage-imports/{token}.csv")
        assert memory_storage.exists(f"vantage-imports/{token}.meta.json")
        got = _read(token)
        assert got.raw == b"Title\nA\n" and got.filename == "a.csv"
        importer.discard_stash(token)
        assert not memory_storage.exists(f"vantage-imports/{token}.csv")
        with pytest.raises(importer.StashExpired):
            _read(token)
        importer.discard_stash(token)  # idempotent

    def test_bound_to_owner_and_model(self, memory_storage):
        token = _stash()
        with pytest.raises(importer.StashExpired):
            _read(token, _User(2))
        with pytest.raises(importer.StashExpired):
            importer.read_stash(user=_User(1), model_label="testapp.other", token=token)

    def test_ttl_expiry_deletes(self, memory_storage, monkeypatch):
        token = _stash()
        real = time.time
        monkeypatch.setattr(importer.time, "time", lambda: real() + importer.STASH_TTL + 5)
        with pytest.raises(importer.StashExpired):
            _read(token)
        assert not memory_storage.exists(f"vantage-imports/{token}.csv")

    def test_error_csv(self, memory_storage):
        token = _stash()
        importer.stash_errors(token=token, result=importer.ImportResult(dry_run=False))
        assert memory_storage.exists(f"vantage-imports/err-{token}.csv")
        assert importer.read_error_csv(user=_User(1), model_label=MODEL, token=token)
        importer.keep_report_only(token)
        assert not memory_storage.exists(f"vantage-imports/{token}.csv")
        assert importer.read_error_csv(user=_User(1), model_label=MODEL, token=token)
        with pytest.raises(importer.StashExpired):
            importer.read_error_csv(user=_User(2), model_label=MODEL, token=token)
        importer.discard_stash(token)
        with pytest.raises(importer.StashExpired):
            importer.read_error_csv(user=_User(1), model_label=MODEL, token=token)

    def test_sweep(self, memory_storage):
        token = _stash()
        assert importer.sweep_stash() == 0
        assert importer.sweep_stash(now=time.time() + importer.STASH_TTL + 5) == 1
        assert not memory_storage.exists(f"vantage-imports/{token}.meta.json")

    @pytest.mark.parametrize("bad", ["../../etc/passwd", "a/b", "", "x" * 10, "a" * 22 + "/.."])
    def test_invalid_tokens_rejected(self, memory_storage, bad):
        with pytest.raises(importer.StashExpired):
            _read(bad)
        with pytest.raises(importer.StashExpired):
            importer.read_error_csv(user=_User(1), model_label=MODEL, token=bad)
        importer.discard_stash(bad)

    def test_unset_keeps_local_disk(self):
        with override_settings(VANTAGE={}):
            token = _stash()
            try:
                assert importer._paths(token)[0].exists()
            finally:
                importer.discard_stash(token)

    def test_filesystem_storage(self, tmp_path):
        cfg = {
            **STORAGE_SETTINGS,
            "imports": {
                "BACKEND": "django.core.files.storage.FileSystemStorage",
                "OPTIONS": {"location": str(tmp_path)},
            },
        }
        with override_settings(STORAGES=cfg, VANTAGE={"IMPORT_STORAGE": "imports"}):
            token = _stash()
            assert (tmp_path / "vantage-imports" / f"{token}.csv").exists()
            importer.discard_stash(token)
            assert not (tmp_path / "vantage-imports" / f"{token}.csv").exists()


class TestSiteSettings:
    def test_plain_site_is_untouched(self):
        with override_settings(VANTAGE={"SITE_TITLE": "Global"}):
            site = VantageSite("plain")
            assert site._settings == {}
            assert site.title == "Global"

    def test_two_sites_are_isolated(self):
        path = "tests.test_site_config_and_import_storage."
        with override_settings(VANTAGE={"SITE_TITLE": "Global", "BRAND_COLOR": "#111111"}):
            a = VantageSite(
                "a", title="Staff", brand_color="#aa0000", permissions=path + "AllowAll"
            )
            b = VantageSite(
                "b",
                settings={"SITE_TITLE": "Partner", "THEME": "dark"},
                permissions=path + "DenyAll",
            )
            c = VantageSite("c")
            assert (a.title, b.title, c.title) == ("Staff", "Partner", "Global")
            assert (a.setting("BRAND_COLOR"), b.setting("BRAND_COLOR")) == ("#aa0000", "#111111")
            assert b.setting("THEME") == "dark" and a.setting("THEME") == "system"
            assert type(a.get_permissions()).__name__ == "AllowAll"
            assert type(b.get_permissions()).__name__ == "DenyAll"
            assert a.get_permissions() is a.get_permissions()
            assert isinstance(c.get_permissions(), PanelPermissions)

    def test_explicit_kwargs_win_over_settings_dict(self):
        assert VantageSite("x", settings={"SITE_TITLE": "dict"}, title="kw").title == "kw"

    def test_bad_permissions_rejected(self):
        with pytest.raises(TypeError):
            VantageSite("bad", permissions="builtins.object").get_permissions()
