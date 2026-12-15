"""Tests for record-level internal notes, optional extras, and static bundle builder."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest import mock

import pytest
from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError
from django.test import RequestFactory
from django.urls import reverse

from tests.testapp.models import Author, Post
from vantage import notes, site
from vantage.models import RecordNote

ROOT = Path(__file__).resolve().parent.parent
POST_DETAIL = "vantage:testapp-post-detail"
POST_NOTE_CREATE = "vantage:testapp-post-note-create"
POST_NOTE_DELETE = "vantage:testapp-post-note-delete"


@pytest.fixture
def author(db):
    return Author.objects.create(name="Ada Lovelace", email="ada@example.com")


@pytest.fixture
def post(db, author):
    return Post.objects.create(
        title="Analytical Engine",
        slug="analytical-engine",
        body="Notes on the engine.",
        author=author,
    )


@pytest.fixture
def other_post(db, author):
    return Post.objects.create(
        title="Difference Engine",
        slug="difference-engine",
        body="Another post.",
        author=author,
    )


def make_staff(username: str, *codenames: str, is_superuser: bool = False) -> User:
    user = User.objects.create_user(
        username,
        f"{username}@example.com",
        "x",
        is_staff=True,
        is_superuser=is_superuser,
    )
    for codename in codenames:
        app_label, name = codename.split(".")
        user.user_permissions.add(
            Permission.objects.get(codename=name, content_type__app_label=app_label)
        )
    return user


# ── service layer (vantage.notes) ───────────────────────────────────────────


class TestNotesService:
    def test_add_and_list_notes_newest_first(self, db, post):
        user = make_staff("alice", "testapp.view_post")
        request = RequestFactory().post("/")
        request.user = user
        panel = site.get_panel(Post)

        first = notes.add_note(request, panel, post, "  First note  ")
        second = notes.add_note(request, panel, post, "Second note")

        assert first.body == "First note"
        assert first.author == user
        assert first.model_label == "testapp.post"
        assert first.object_id == str(post.pk)
        assert str(first) == f"testapp.post#{post.pk}: First note"

        listed = notes.notes_for(Post, post.pk)
        assert [n.pk for n in listed] == [second.pk, first.pk]

    def test_empty_and_whitespace_body_rejected(self, db, post):
        user = make_staff("alice", "testapp.view_post")
        request = RequestFactory().post("/")
        request.user = user
        panel = site.get_panel(Post)

        with pytest.raises(ValidationError):
            notes.add_note(request, panel, post, "")
        with pytest.raises(ValidationError):
            notes.add_note(request, panel, post, "   \n\t  ")
        assert RecordNote.objects.count() == 0

    def test_body_exceeding_max_length_rejected(self, db, post):
        user = make_staff("alice", "testapp.view_post")
        request = RequestFactory().post("/")
        request.user = user
        panel = site.get_panel(Post)

        with pytest.raises(ValidationError):
            notes.add_note(request, panel, post, "x" * (notes.MAX_NOTE_LENGTH + 1))

    def test_add_note_requires_view_permission(self, db, post):
        user = make_staff("no_perms")
        request = RequestFactory().post("/")
        request.user = user
        panel = site.get_panel(Post)

        with pytest.raises(PermissionDenied):
            notes.add_note(request, panel, post, "Sneaky note")
        assert RecordNote.objects.count() == 0

    def test_delete_permissions(self, db, post):
        alice = make_staff("alice", "testapp.view_post")
        bob = make_staff("bob", "testapp.view_post")
        boss = make_staff("boss", is_superuser=True)
        panel = site.get_panel(Post)

        req_alice = RequestFactory().post("/")
        req_alice.user = alice
        req_bob = RequestFactory().post("/")
        req_bob.user = bob
        req_boss = RequestFactory().post("/")
        req_boss.user = boss

        note_one = notes.add_note(req_alice, panel, post, "Alice's note")
        note_two = notes.add_note(req_alice, panel, post, "Alice's second note")

        assert notes.can_delete(req_alice, note_one) is True
        assert notes.can_delete(req_bob, note_one) is False
        assert notes.can_delete(req_boss, note_one) is True

        # Non-author non-superuser denied
        with pytest.raises(PermissionDenied):
            notes.delete_note(req_bob, note_one)
        assert RecordNote.objects.filter(pk=note_one.pk).exists()

        # Author allowed
        notes.delete_note(req_alice, note_one)
        assert not RecordNote.objects.filter(pk=note_one.pk).exists()

        # Superuser allowed on another user's note
        notes.delete_note(req_boss, note_two)
        assert not RecordNote.objects.filter(pk=note_two.pk).exists()

    def test_notes_for_fails_soft_when_table_missing(self, db, post):
        with mock.patch.object(
            RecordNote.objects, "filter", side_effect=OperationalError("no such table")
        ):
            assert notes.notes_for(Post, post.pk) == []
        assert notes.notes_for(None, post.pk) == []
        assert notes.notes_for(Post, None) == []


# ── views & detail page integration ─────────────────────────────────────────


class TestNotesViews:
    def test_create_and_render_note_on_detail_page(self, client, db, post):
        alice = make_staff("alice", "testapp.view_post")
        client.force_login(alice)

        create_url = reverse(POST_NOTE_CREATE, args=[post.pk])
        detail_url = reverse(POST_DETAIL, args=[post.pk])

        response = client.post(create_url, {"body": "Follow up with customer"})
        assert response.status_code == 302
        assert response["Location"] == detail_url

        detail = client.get(detail_url)
        assert detail.status_code == 200
        html = detail.content.decode()
        assert "Internal notes" in html
        assert "Follow up with customer" in html

    def test_empty_body_rejected_by_view(self, client, db, post):
        alice = make_staff("alice", "testapp.view_post")
        client.force_login(alice)

        response = client.post(reverse(POST_NOTE_CREATE, args=[post.pk]), {"body": "   "})
        assert response.status_code == 302
        assert RecordNote.objects.count() == 0

    def test_create_requires_view_permission(self, client, db, post):
        no_perms = make_staff("no_perms")
        client.force_login(no_perms)

        response = client.post(reverse(POST_NOTE_CREATE, args=[post.pk]), {"body": "Nope"})
        assert response.status_code == 403
        assert RecordNote.objects.count() == 0

    def test_unauthenticated_redirects_to_login(self, client, db, post):
        response = client.post(reverse(POST_NOTE_CREATE, args=[post.pk]), {"body": "Anon"})
        assert response.status_code == 302
        assert "login" in response["Location"]

    def test_delete_view_author_other_and_superuser(self, client, db, post):
        alice = make_staff("alice", "testapp.view_post")
        bob = make_staff("bob", "testapp.view_post")
        boss = make_staff("boss", is_superuser=True)

        note_one = RecordNote.objects.create(
            model_label="testapp.post",
            object_id=str(post.pk),
            author=alice,
            body="Note one",
        )
        note_two = RecordNote.objects.create(
            model_label="testapp.post",
            object_id=str(post.pk),
            author=alice,
            body="Note two",
        )

        # Bob (other non-superuser) gets 403
        client.force_login(bob)
        resp = client.post(reverse(POST_NOTE_DELETE, args=[post.pk, note_one.pk]))
        assert resp.status_code == 403
        assert RecordNote.objects.filter(pk=note_one.pk).exists()

        # Alice (author) succeeds
        client.force_login(alice)
        resp = client.post(reverse(POST_NOTE_DELETE, args=[post.pk, note_one.pk]))
        assert resp.status_code == 302
        assert not RecordNote.objects.filter(pk=note_one.pk).exists()

        # Boss (superuser) can delete Alice's remaining note
        client.force_login(boss)
        resp = client.post(reverse(POST_NOTE_DELETE, args=[post.pk, note_two.pk]))
        assert resp.status_code == 302
        assert not RecordNote.objects.filter(pk=note_two.pk).exists()

    def test_cross_record_note_delete_returns_404(self, client, db, post, other_post):
        boss = make_staff("boss", is_superuser=True)
        client.force_login(boss)

        note = RecordNote.objects.create(
            model_label="testapp.post",
            object_id=str(post.pk),
            author=boss,
            body="Belongs to first post",
        )

        resp = client.post(reverse(POST_NOTE_DELETE, args=[other_post.pk, note.pk]))
        assert resp.status_code == 404
        assert RecordNote.objects.filter(pk=note.pk).exists()

    def test_get_redirects_to_detail(self, client, db, post):
        alice = make_staff("alice", "testapp.view_post")
        client.force_login(alice)

        resp = client.get(reverse(POST_NOTE_CREATE, args=[post.pk]))
        assert resp.status_code == 302
        assert resp["Location"] == reverse(POST_DETAIL, args=[post.pk])


# ── optional dependencies & static bundle builder ───────────────────────────


class TestOptionalDependencies:
    def test_pyproject_declares_optional_extras(self):
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        extras = data["project"]["optional-dependencies"]
        assert "images" in extras
        assert any(dep.startswith("Pillow") for dep in extras["images"])
        assert "all" in extras
        assert any(dep.startswith("Pillow") for dep in extras["all"])


class TestBuildBundlesScript:
    def _load_module(self):
        script_path = ROOT / "scripts" / "build_bundles.py"
        spec = importlib.util.spec_from_file_location("build_bundles", script_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_build_and_check_mode(self, tmp_path):
        script = ROOT / "scripts" / "build_bundles.py"
        out_dir = tmp_path / "bundles"

        # --check fails before bundles exist
        res_missing = subprocess.run(
            [sys.executable, str(script), "--check", "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        assert res_missing.returncode == 1

        # Build succeeds and creates deterministic CSS + JS bundles
        res_build = subprocess.run(
            [sys.executable, str(script), "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        assert res_build.returncode == 0

        css_bundle = (out_dir / "vantage-core.css").read_text(encoding="utf-8")
        js_bundle = (out_dir / "vantage-core.js").read_text(encoding="utf-8")

        for name in ("vantage.css", "vantage-auth.css", "vantage-audit.css", "vantage-mobile.css"):
            assert f"/* === source: {name} === */" in css_bundle
        for name in ("vantage.js", "vantage-palette.js", "combobox.js"):
            assert f"/* === source: {name} === */" in js_bundle

        # --check passes immediately after build
        res_ok = subprocess.run(
            [sys.executable, str(script), "--check", "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        assert res_ok.returncode == 0

        # Mutating a bundle causes --check to fail
        (out_dir / "vantage-core.js").write_text("// stale\n", encoding="utf-8")
        res_stale = subprocess.run(
            [sys.executable, str(script), "--check", "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        assert res_stale.returncode == 1

    def test_output_is_deterministic(self, tmp_path):
        mod = self._load_module()
        first = mod.render_bundle("vantage-core.css", mod.BUNDLES["vantage-core.css"])
        second = mod.render_bundle("vantage-core.css", mod.BUNDLES["vantage-core.css"])
        assert first == second
