"""Form ergonomics: dependent/chained comboboxes and auto-slug prepopulated fields."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from django import forms
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from tests.testapp.models import Author, Category, Comment, Post, ZCredential
from vantage.models import FieldPermission
from vantage.panels import ModelPanel
from vantage.widgets import SearchSelect, build_form_class

AUTOCOMPLETE_URL = "vantage:autocomplete"
STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "vantage" / "static" / "vantage"


@pytest.fixture
def boss(client, db):
    client.force_login(User.objects.create_superuser("erg_boss", "erg_boss@example.com", "x"))
    return client


@pytest.fixture
def posts_by_author(db):
    ada = Author.objects.create(name="Ada Lovelace", email="ada_erg@example.com")
    grace = Author.objects.create(name="Grace Hopper", email="grace_erg@example.com")
    p1 = Post.objects.create(
        title="Analytical Engine Notes",
        slug="analytical-engine-notes",
        body="Body 1",
        status=Post.Status.PUBLISHED,
        author=ada,
    )
    p2 = Post.objects.create(
        title="Compiler Design",
        slug="compiler-design",
        body="Body 2",
        status=Post.Status.DRAFT,
        author=grace,
    )
    p3 = Post.objects.create(
        title="Algorithm Draft",
        slug="algorithm-draft",
        body="Body 3",
        status=Post.Status.DRAFT,
        author=ada,
    )
    return ada, grace, [p1, p2, p3]


def _json(response):
    return json.loads(response.content)


# ── AutocompleteView dependent filtering ────────────────────────────────────


class TestAutocompleteDependsFilter:
    def test_filters_by_fk_field_name(self, boss, posts_by_author):
        ada, _grace, _posts = posts_by_author
        resp = boss.get(
            reverse(AUTOCOMPLETE_URL),
            {
                "model": "testapp.Post",
                "depends_field": "author",
                "depends_value": str(ada.pk),
            },
        )
        assert resp.status_code == 200
        texts = [r["text"] for r in _json(resp)["results"]]
        assert sorted(texts) == ["Algorithm Draft", "Analytical Engine Notes"]

    def test_filters_by_fk_attname(self, boss, posts_by_author):
        _ada, grace, _posts = posts_by_author
        resp = boss.get(
            reverse(AUTOCOMPLETE_URL),
            {
                "model": "testapp.Post",
                "depends_field": "author_id",
                "depends_value": str(grace.pk),
            },
        )
        assert resp.status_code == 200
        texts = [r["text"] for r in _json(resp)["results"]]
        assert texts == ["Compiler Design"]

    def test_filters_by_concrete_non_relation_field_and_search_term(self, boss, posts_by_author):
        resp = boss.get(
            reverse(AUTOCOMPLETE_URL),
            {
                "model": "testapp.Post",
                "depends_field": "status",
                "depends_value": Post.Status.DRAFT,
                "q": "Compiler",
            },
        )
        assert resp.status_code == 200
        texts = [r["text"] for r in _json(resp)["results"]]
        assert texts == ["Compiler Design"]

    @pytest.mark.parametrize(
        "bad_field",
        [
            "author__email",
            "author__name__icontains",
            "title__icontains",
            "nonexistent_field",
            "tags",  # M2M (not concrete)
            "comments",  # reverse FK (not concrete)
            "-author",
        ],
    )
    def test_rejects_invalid_or_traversal_depends_field(self, boss, posts_by_author, bad_field):
        ada, _grace, _posts = posts_by_author
        resp = boss.get(
            reverse(AUTOCOMPLETE_URL),
            {
                "model": "testapp.Post",
                "depends_field": bad_field,
                "depends_value": str(ada.pk),
            },
        )
        assert resp.status_code == 200
        assert _json(resp)["results"] == []

    def test_blocks_sensitive_depends_field(self, boss, db):
        ZCredential.objects.create(name="Prod Key", api_token="sk_live_secret_123456")
        resp = boss.get(
            reverse(AUTOCOMPLETE_URL),
            {
                "model": "testapp.ZCredential",
                "depends_field": "api_token",
                "depends_value": "sk_live_secret_123456",
            },
        )
        assert resp.status_code == 200
        assert _json(resp)["results"] == []

    @pytest.mark.parametrize("depends_field", ["author", "author_id"])
    def test_blocks_hidden_depends_field(self, client, posts_by_author, depends_field):
        ada, _grace, _posts = posts_by_author
        role = Group.objects.create(name="RestrictedViewer")
        post_ct = ContentType.objects.get_for_model(Post)
        role.permissions.add(Permission.objects.get(content_type=post_ct, codename="view_post"))
        FieldPermission.objects.create(
            group=role,
            content_type=post_ct,
            field_name="author",
            level="hidden",
        )
        staff = User.objects.create_user("hidden_tester", password="x", is_staff=True)
        staff.groups.add(role)
        client.force_login(User.objects.get(pk=staff.pk))

        resp = client.get(
            reverse(AUTOCOMPLETE_URL),
            {
                "model": "testapp.Post",
                "depends_field": depends_field,
                "depends_value": str(ada.pk),
            },
        )
        assert resp.status_code == 200
        assert _json(resp)["results"] == []

    @pytest.mark.parametrize("bad_value", ["not-an-int", "", "   ", "1; DROP TABLE post"])
    def test_malformed_depends_value_returns_empty_list_not_500(
        self, boss, posts_by_author, bad_value
    ):
        resp = boss.get(
            reverse(AUTOCOMPLETE_URL),
            {
                "model": "testapp.Post",
                "depends_field": "author",
                "depends_value": bad_value,
            },
        )
        assert resp.status_code == 200
        assert _json(resp)["results"] == []


# ── ModelPanel configuration & widget rendering ─────────────────────────────


class TestModelPanelFormErgonomics:
    def test_get_depends_on_normalises_string_and_tuple(self):
        class ChainedPanel(ModelPanel):
            depends_on = {
                "category": "author",
                "tags": ("category", "category_id"),
            }

        panel = ChainedPanel(Post)
        assert panel.get_depends_on() == {
            "category": ("author", "author"),
            "tags": ("category", "category_id"),
        }
        # Default ModelPanel returns an empty dict without sharing mutable state.
        assert ModelPanel(Post).get_depends_on() == {}

    def test_get_prepopulated_fields_normalises_sequences(self):
        class SlugPanel(ModelPanel):
            prepopulated_fields = {
                "slug": ("title", "summary"),
                "summary": ["title"],
            }

        panel = SlugPanel(Post)
        assert panel.get_prepopulated_fields() == {
            "slug": ("title", "summary"),
            "summary": ("title",),
        }
        assert ModelPanel(Post).get_prepopulated_fields() == {}

    def test_depends_on_emits_attributes_and_forces_combobox_below_threshold(self, db):
        # Fewer than RELATION_SEARCH_THRESHOLD rows: normally a plain <select>,
        # but depends_on must force SearchSelect combobox enhancement.
        Category.objects.create(name="Tech", slug="tech")
        Category.objects.create(name="Science", slug="science")

        class DependentPostPanel(ModelPanel):
            fields = ["author", "category"]
            depends_on = {"category": ("author", "author_id")}

        form_cls = build_form_class(DependentPostPanel(Post))
        form = form_cls()
        widget = form.fields["category"].widget
        assert isinstance(widget, SearchSelect)
        assert widget.attrs["data-vantage-depends-parent"] == "author"
        assert widget.attrs["data-vantage-depends-field"] == "author_id"
        assert widget.attrs["data-vantage-search"] == "1"

        rendered = str(form["category"])
        assert "data-vantage-combobox" in rendered
        assert 'data-vantage-depends-parent="author"' in rendered
        assert 'data-vantage-depends-field="author_id"' in rendered

    def test_depends_on_upgrades_plain_select_override(self, db):
        Category.objects.create(name="General", slug="general")

        class OverridePanel(ModelPanel):
            fields = ["author", "category"]
            widgets = {"category": forms.Select()}
            depends_on = {"category": "author"}

        form_cls = build_form_class(OverridePanel(Post))
        form = form_cls()
        assert isinstance(form.fields["category"].widget, SearchSelect)
        assert 'data-vantage-depends-parent="author"' in str(form["category"])
        assert 'data-vantage-depends-field="author"' in str(form["category"])

    def test_prepopulated_fields_emits_data_attributes(self):
        class SlugPostPanel(ModelPanel):
            fields = ["title", "summary", "slug"]
            prepopulated_fields = {"slug": ("title", "summary")}

        form_cls = build_form_class(SlugPostPanel(Post))
        form = form_cls()
        slug_attrs = form.fields["slug"].widget.attrs
        assert slug_attrs["data-vantage-prepopulate-from"] == "title,summary"
        assert slug_attrs["data-vantage-prepopulate-max"] == str(
            Post._meta.get_field("slug").max_length
        )
        assert "data-vantage-prepopulate-from" not in form.fields["title"].widget.attrs

        rendered = str(form["slug"])
        assert 'data-vantage-prepopulate-from="title,summary"' in rendered
        assert 'data-vantage-prepopulate-max="50"' in rendered

    def test_inline_prefix_preserves_attributes(self, db):
        class CommentPanel(ModelPanel):
            fields = ["post", "author_name"]
            depends_on = {"post": "author_name"}
            prepopulated_fields = {"author_name": ("post",)}

        form_cls = build_form_class(CommentPanel(Comment))
        form = form_cls(prefix="comments-0")
        rendered_post = str(form["post"])
        rendered_author = str(form["author_name"])
        assert 'name="comments-0-post"' in rendered_post
        assert 'data-vantage-depends-parent="author_name"' in rendered_post
        assert 'name="comments-0-author_name"' in rendered_author
        assert 'data-vantage-prepopulate-from="post"' in rendered_author


# ── JavaScript wiring checks ────────────────────────────────────────────────


class TestJavaScriptWiring:
    def test_combobox_js_wires_dependent_filtering_and_prefix_resolution(self):
        src = (STATIC_DIR / "combobox.js").read_text(encoding="utf-8")
        assert "data-vantage-depends-parent" in src
        assert "data-vantage-depends-field" in src
        assert "depends_field=" in src
        assert "depends_value=" in src
        assert 'lastIndexOf("-")' in src
        assert 'addEventListener("change"' in src

    def test_vantage_js_wires_prepopulate_and_dynamic_content(self):
        src = (STATIC_DIR / "vantage.js").read_text(encoding="utf-8")
        assert "function initPrepopulate" in src
        assert "data-vantage-prepopulate-from" in src
        assert "data-vantage-prepopulate-max" in src
        assert "data-prepopulate-ready" in src
        assert 'normalize("NFKD")' in src
        assert 'lastIndexOf("-")' in src
        assert "vantage:content" in src
