"""Regression tests for the core audit fixes across views, panels, filters, listquery,
search, actions, stats, export, pagination, concurrency, and optimizer."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, models
from django.db.models import Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import QueryDict
from django.test import Client, RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from tests.testapp.models import Archive, Author, Category, DqContact, Order, Post, Tag
from vantage import export as export_mod
from vantage import listquery, optimizer, panels, stats
from vantage.actions import Selection, action
from vantage.concurrency import field_diff
from vantage.filters import EMPTY, MAX_FACET_CHOICES, RelatedFilter, apply_facet_counts
from vantage.pagination import KeysetPaginator, encode_cursor
from vantage.permissions import PanelPermissions
from vantage.search import GlobalSearch
from vantage.sites import VantageSite
from vantage.views import DetailView, ListView

User = get_user_model()


@pytest.fixture
def staff_user(db):
    return User.objects.create_superuser("audit_admin", "audit@example.com", "pw")


@pytest.fixture
def rf():
    return RequestFactory()


# ── 1. views.py ─────────────────────────────────────────────────────────────


class TestViewsAuditFixes:
    def test_detail_related_uses_scoped_count_once_and_checks_unregistered_perm(self, db, rf):
        author = Author.objects.create(name="Ada", email="ada-rel@example.com")
        Post.objects.create(title="Visible", slug="vis-1", body="b", author=author)
        Post.objects.create(title="Hidden", slug="hid-1", body="b", author=author)

        site = VantageSite(name="audit-detail")
        site.register(Author)
        site.register(Post)

        staff = User.objects.create_user("staff_rel", "sr@example.com", "pw", is_staff=True)
        request = rf.get("/")
        request.user = staff

        class ScopedPermissions(PanelPermissions):
            def has_model_perm(self, req, model, action):
                # Allow Author and Post, deny unregistered Order/ZCredential/etc.
                return model in (Author, Post)

            def filter_queryset(self, req, queryset, action):
                if queryset.model is Post:
                    return queryset.filter(title="Visible")
                return queryset

        view = DetailView(site=site, panel=site.get_panel(Author))
        view.request = request
        view.permissions = ScopedPermissions()

        with CaptureQueriesContext(connection) as queries:
            blocks = view._related(author)

        # Only Post is permitted; unregistered Order/ZCredential were denied by has_model_perm.
        assert [b["label"] for b in blocks] == ["Posts"]
        assert blocks[0]["count"] == 1
        assert blocks[0]["more"] == 0
        # Only ONE COUNT(*) query was issued (not two manager.count() calls).
        count_queries = [q["sql"] for q in queries if "COUNT(" in q["sql"].upper()]
        assert len(count_queries) == 1

    def test_list_post_bulk_action_narrows_by_action_permission(self, db, rf, staff_user):
        author = Author.objects.create(name="Ada", email="ada-act@example.com")
        p1 = Post.objects.create(title="Editable", slug="ed-1", body="b", author=author)
        p2 = Post.objects.create(title="ReadOnly", slug="ro-1", body="b", author=author)
        touched = []

        class CustomPostPanel(panels.ModelPanel):
            actions = ["touch"]

            @action(label="Touch", permission="change")
            def touch(self, request, queryset):
                touched.extend(list(queryset.values_list("pk", flat=True)))
                return f"Touched {len(touched)}"

        site = VantageSite(name="audit-act")
        site.register(Post, CustomPostPanel)

        class SplitPermissions(PanelPermissions):
            def has_model_perm(self, req, model, action):
                return True

            def filter_queryset(self, req, queryset, action):
                if action == "change":
                    return queryset.filter(title="Editable")
                return queryset

        request = rf.post("/", {"action": "touch", "selected": [str(p1.pk), str(p2.pk)]})
        request.user = staff_user
        # Attach dummy messages storage
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.backends.db import SessionStore

        request.session = SessionStore()
        request._messages = FallbackStorage(request)

        view = ListView(site=site, panel=site.get_panel(Post))
        view.request = request
        view.permissions = SplitPermissions()
        response = view.post(request)

        assert response.status_code == 302
        assert touched == [p1.pk]

    def test_column_header_matches_tightened_sortability(self):
        panel = panels.ModelPanel(DqContact)
        assert ListView._column_header(panel, "name", None)["sortable"] is True
        assert ListView._column_header(panel, "target", None)["sortable"] is False
        assert ListView._column_header(panel, "name__bogus", None)["sortable"] is False

    def test_get_trash_count_uses_bounded_count(self, db, rf, staff_user):
        now = timezone.now()
        Archive.objects.bulk_create([Archive(title=f"A{i}", deleted_at=now) for i in range(5)])
        panel = panels.ModelPanel(Archive)
        request = rf.get("/")
        request.user = staff_user
        view = ListView(panel=panel)
        view.request = request

        with override_settings(VANTAGE={"LIST_COUNT_CAP": 3, "LIST_COUNT_ESTIMATES": False}):
            assert view.get_trash_count(panel, request) == "3+"

        with override_settings(VANTAGE={"LIST_COUNT_CAP": 10, "LIST_COUNT_ESTIMATES": False}):
            assert view.get_trash_count(panel, request) == 5

    def test_theme_view_requires_auth_and_csrf(self, db, staff_user):
        url = reverse("vantage:theme")
        # Anonymous POST redirects to login (SiteView.dispatch enforces auth)
        anon_client = Client()
        resp = anon_client.post(url, {"theme": "dark"})
        assert resp.status_code == 302

        # Authenticated POST without CSRF token is rejected with 403
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(staff_user)
        resp_no_csrf = csrf_client.post(url, {"theme": "dark"})
        assert resp_no_csrf.status_code == 403


# ── 2. panels.py ────────────────────────────────────────────────────────────


class TestPanelsAuditFixes:
    def test_list_paths_excludes_list_search_and_plans_once(self, db, rf, staff_user, monkeypatch):
        class NarrowPanel(panels.ModelPanel):
            list_display = ["title"]
            list_search = ["author__name", "tags__name"]

        panel = NarrowPanel(Post)
        request = rf.get("/")
        request.user = staff_user

        calls = 0
        real_plan = panels.plan_related

        def counting_plan(*args, **kwargs):
            nonlocal calls
            calls += 1
            return real_plan(*args, **kwargs)

        monkeypatch.setattr(panels, "plan_related", counting_plan)

        qs = panel.get_list_queryset(request)
        assert calls == 1
        assert not qs.query.select_related
        assert not qs._prefetch_related_lookups

    def test_trash_queryset_applies_optimisations_and_custom_scoping(self, db, rf, staff_user):
        now = timezone.now()
        Archive.objects.create(title="Keep", deleted_at=now)
        Archive.objects.create(title="Skip", deleted_at=now)

        class ScopedArchivePanel(panels.ModelPanel):
            ordering = ["title"]

            def get_queryset(self, request):
                return super().get_queryset(request).filter(title="Keep")

        panel = ScopedArchivePanel(Archive)
        request = rf.get("/?trash=1")
        request.user = staff_user

        qs = panel.get_trash_queryset(request)
        assert list(qs.query.order_by) == ["title"]
        assert [a.title for a in qs] == ["Keep"]


# ── 3. filters.py ───────────────────────────────────────────────────────────


class TestFiltersAuditFixes:
    def test_related_filter_high_cardinality_with_empty_does_not_crash(self, db):
        Category.objects.bulk_create(
            [Category(name=f"Cat {i}", slug=f"cat-{i}") for i in range(MAX_FACET_CHOICES + 5)]
        )
        from vantage.introspection import resolve_path

        hops = resolve_path(Post, "category")
        filt = RelatedFilter("category", hops, QueryDict(f"category={EMPTY}"))
        options = filt.options()
        values = [v for v, _label in options]
        assert EMPTY in values
        assert filt.values == [EMPTY]


# ── 4. listquery.py ─────────────────────────────────────────────────────────


class TestListQueryAuditFixes:
    def test_resolve_sort_rejects_gfk_and_partial_paths(self, rf):
        panel = panels.ModelPanel(DqContact)
        panel.list_display = ["name", "target", "name__bogus", "ghost__name"]

        assert listquery.resolve_sort(panel, rf.get("/?sort=target")) is None
        assert listquery.resolve_sort(panel, rf.get("/?sort=name__bogus")) is None
        assert listquery.resolve_sort(panel, rf.get("/?sort=ghost__name")) is not None

    def test_multivalued_search_deduplicates_rows_and_facet_counts(self, db, rf, staff_user):
        author = Author.objects.create(name="Ada", email="ada-mv@example.com")
        post = Post.objects.create(
            title="Solo", slug="solo-mv", body="b", author=author, status=Post.Status.DRAFT
        )
        t1 = Tag.objects.create(name="django-core")
        t2 = Tag.objects.create(name="django-orm")
        post.tags.add(t1, t2)

        class TagSearchPanel(panels.ModelPanel):
            list_search = ["tags__name"]
            list_filter = ["status"]

        panel = TagSearchPanel(Post)
        request = rf.get("/?q=django")
        request.user = staff_user

        lq = listquery.build(panel, request, PanelPermissions())
        assert list(lq.queryset) == [post]

        apply_facet_counts(lq.filters, lq.base)
        status_choices = {c.value: c.count for c in lq.filters[0].choices()}
        assert status_choices[Post.Status.DRAFT] == 1


# ── 5. search.py ────────────────────────────────────────────────────────────


class TestSearchAuditFixes:
    def test_global_search_excludes_soft_deleted_records(self, db, rf, staff_user):
        Archive.objects.create(title="VisibleNeedle", deleted_at=None)
        Archive.objects.create(title="TrashedNeedle", deleted_at=timezone.now())

        site = VantageSite(name="audit-search")
        site.register(Archive)

        request = rf.get("/?q=Needle")
        request.user = staff_user

        groups = GlobalSearch(site, request).search("Needle")
        labels = [hit.label for g in groups for hit in g.hits]
        assert "VisibleNeedle" in labels
        assert "TrashedNeedle" not in labels


# ── 6. actions.py ───────────────────────────────────────────────────────────


class TestActionsAuditFixes:
    def test_selection_apply_coerces_and_drops_invalid_pks(self, db):
        author = Author.objects.create(name="Ada", email="ada-sel@example.com")
        p1 = Post.objects.create(title="P1", slug="sel-1", body="b", author=author)
        p2 = Post.objects.create(title="P2", slug="sel-2", body="b", author=author)

        # All invalid IDs -> empty queryset without ValueError
        sel_bad = Selection(select_all=False, ids=["not-an-int", ""], excluded=[])
        assert list(sel_bad.apply(Post.objects.all())) == []

        # Mixed valid and invalid IDs -> only valid ID matched
        sel_mixed = Selection(select_all=False, ids=["bad", str(p1.pk)], excluded=[])
        assert list(sel_mixed.apply(Post.objects.all())) == [p1]

        # select_all with invalid excluded -> all rows returned
        sel_all_bad_excl = Selection(select_all=True, ids=[], excluded=["bad"])
        assert set(sel_all_bad_excl.apply(Post.objects.all())) == {p1, p2}

        # select_all with mixed excluded -> valid excluded dropped
        sel_all_mixed = Selection(select_all=True, ids=[], excluded=["bad", str(p1.pk)])
        assert list(sel_all_mixed.apply(Post.objects.all())) == [p2]


# ── 7. stats.py ─────────────────────────────────────────────────────────────


class TestStatsAuditFixes:
    def test_with_window_walks_composite_and_wrapped_aggregates(self, db):
        author = Author.objects.create(name="Ada", email="ada-stat@example.com")
        now = timezone.now()
        o_prev = Order.objects.create(
            number="PREV-1", customer=author, total=Decimal("100.00"), status=Order.Status.PAID
        )
        o_curr = Order.objects.create(
            number="CURR-1", customer=author, total=Decimal("250.00"), status=Order.Status.PAID
        )
        # Put o_curr yesterday and o_prev two days ago; span=1 day -> prev window=2 days ago
        day_curr = now - dt.timedelta(days=1)
        day_prev = now - dt.timedelta(days=2)
        Order.objects.filter(pk=o_curr.pk).update(created_at=day_curr)
        Order.objects.filter(pk=o_prev.pk).update(created_at=day_prev)

        stat_coalesce = stats.Stat(
            label="Revenue",
            value=Coalesce(Sum("total"), Value(Decimal("0.00"))),
            trend="created_at",
        )
        refunded_sum = Coalesce(
            Sum("total", filter=Q(status=Order.Status.REFUNDED)), Value(Decimal("0.00"))
        )
        stat_diff = stats.Stat(
            label="Net",
            value=Sum("total") - refunded_sum,
            trend="created_at",
        )

        result = stats.compute_stats(
            Order.objects.filter(pk=o_curr.pk),
            [stat_coalesce, stat_diff],
            baseline=Order.objects.all(),
        )
        assert result[0].value == 250.0
        assert result[0].trend is not None
        assert result[0].trend.previous == 100.0
        assert result[0].trend.delta == 150.0

        assert result[1].value == 250.0
        assert result[1].trend is not None
        assert result[1].trend.previous == 100.0

    def test_compute_callable_degrades_trend_on_exception(self, db):
        author = Author.objects.create(name="Ada", email="ada-call@example.com")
        Order.objects.create(number="CALL-1", customer=author, total=Decimal("50.00"))

        calls = 0

        def flaky(qs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ZeroDivisionError("boom on trend")
            return qs.count()

        stat = stats.Stat(label="Count", value=flaky, trend="created_at")
        result = stats.compute_stats(Order.objects.all(), [stat])
        assert result[0].value == 1
        assert result[0].error is None
        assert result[0].trend is None

    def test_group_labels_handles_optgroup_choices(self):
        class OptgroupModel(models.Model):
            GROUPED = [
                ("Active", [("open", "Open"), ("wip", "In Progress")]),
                ("Done", [("closed", "Closed")]),
            ]
            state = models.CharField(max_length=20, choices=GROUPED)

            class Meta:
                app_label = "testapp"
                managed = False

        _terminal, labels = stats._group_labels(OptgroupModel, "state")
        assert labels == {"open": "Open", "wip": "In Progress", "closed": "Closed"}

    def test_timeseries_marks_truncated_when_gap_fill_hits_cap(self, db):
        author = Author.objects.create(name="Ada", email="ada-ts@example.com")
        o1 = Order.objects.create(number="TS-1", customer=author, total=Decimal("10.00"))
        o2 = Order.objects.create(number="TS-2", customer=author, total=Decimal("20.00"))
        base = timezone.now()
        Order.objects.filter(pk=o1.pk).update(created_at=base - dt.timedelta(days=600))
        Order.objects.filter(pk=o2.pk).update(created_at=base)

        chart = stats.Chart.timeseries("Daily", date="created_at", value=Sum("total"), bucket="day")
        result = stats.compute_charts(Order.objects.all(), [chart])
        assert len(result[0].labels) == stats.MAX_POINTS
        assert result[0].truncated is True


# ── 8. export.py ────────────────────────────────────────────────────────────


class TestExportAuditFixes:
    def test_export_resolves_panel_methods_m2m_and_preresolves_paths(self, db, monkeypatch):
        author = Author.objects.create(name="Ada", email="ada-exp@example.com")
        t1 = Tag.objects.create(name="alpha")
        t2 = Tag.objects.create(name="beta")
        for i in range(3):
            p = Post.objects.create(title=f"Post {i}", slug=f"exp-{i}", body="b", author=author)
            p.tags.add(t1, t2)

        class ExportPanel(panels.ModelPanel):
            def custom_col(self, obj):
                return f"CUSTOM:{obj.title}"

        panel = ExportPanel(Post)

        from vantage import introspection

        resolve_calls = 0
        real_resolve = introspection.resolve_path

        def spy_resolve(*args, **kwargs):
            nonlocal resolve_calls
            resolve_calls += 1
            return real_resolve(*args, **kwargs)

        monkeypatch.setattr(introspection, "resolve_path", spy_resolve)

        rows = list(
            export_mod._rows(
                Post.objects.all().order_by("slug"),
                ["custom_col", "tags", "author__name"],
                ["Custom", "Tags", "Author"],
                panel=panel,
            )
        )
        # Header + 3 rows
        assert len(rows) == 4
        assert rows[1][0] == "CUSTOM:Post 0"
        assert "alpha" in rows[1][1] and "beta" in rows[1][1]
        assert "None" not in rows[1][1]
        assert rows[1][2] == "Ada"
        # Pre-resolved once per non-panel-method column (2), not 2 * 3 rows = 6!
        assert resolve_calls == 2

    def test_attach_falls_back_for_non_ascii_filename(self, db):
        response = export_mod.stream_csv(Post.objects.none(), ["title"], ["Title"], "日本語")
        assert response["Content-Disposition"] == 'attachment; filename="export.csv"'

    def test_check_binary_cap_uses_bounded_query(self, db):
        author = Author.objects.create(name="Ada", email="ada-cap@example.com")
        Post.objects.bulk_create(
            [Post(title=f"P{i}", slug=f"cap-{i}", body="b", author=author) for i in range(5)]
        )
        with override_settings(VANTAGE={"EXPORT_BINARY_MAX_ROWS": 3}):
            with CaptureQueriesContext(connection) as queries:
                with pytest.raises(export_mod.ExportTooLarge) as exc_info:
                    export_mod.check_binary_cap("xlsx", Post.objects.all())
        assert exc_info.value.rows == 4
        assert any("LIMIT 4" in q["sql"].upper() for q in queries)


# ── 9. pagination.py ────────────────────────────────────────────────────────


class TestPaginationAuditFixes:
    def test_keyset_empty_page_gates_has_next_and_has_previous(self, db):
        author = Author.objects.create(name="Ada", email="ada-kp@example.com")
        p1 = Post.objects.create(title="P1", slug="kp-1", body="b", author=author)

        qs = Post.objects.order_by("pk")
        paginator = KeysetPaginator(qs, per_page=10)

        # Forward cursor past the last row -> empty page
        past_end = encode_cursor([p1.pk], backwards=False)
        page_fwd = paginator.page(past_end)
        assert list(page_fwd) == []
        assert page_fwd.has_next is False
        assert page_fwd.has_previous is False

        # Backward cursor before the first row -> empty page
        before_start = encode_cursor([p1.pk], backwards=True)
        page_bwd = paginator.page(before_start)
        assert list(page_bwd) == []
        assert page_bwd.has_next is False
        assert page_bwd.has_previous is False


# ── 10. concurrency.py ──────────────────────────────────────────────────────


class TestConcurrencyAuditFixes:
    def test_field_diff_handles_fk_without_n_plus_1_and_catches_bad_values(self, db):
        author = Author.objects.create(name="Ada", email="ada-cc@example.com")
        post = Post.objects.create(title="T", slug="cc-1", body="b", author=author)
        # Re-fetch without select_related so accessing post.author would hit the DB.
        fresh = Post.objects.get(pk=post.pk)

        with CaptureQueriesContext(connection) as queries:
            diff = field_diff(
                fresh,
                {"author": str(author.pk), "view_count": ["unhashable-list"]},
            )

        assert len(queries) == 0
        assert diff["author"]["conflict"] is False
        assert diff["author"]["mine"] == author.pk
        assert diff["author"]["theirs"] == author.pk
        assert diff["view_count"]["conflict"] is True


# ── 11. optimizer.py ────────────────────────────────────────────────────────


class TestOptimizerAuditFixes:
    def test_plan_related_keeps_hops_after_multivalued_and_deduplicates_prefetch(self):
        select, prefetch = optimizer.plan_related(
            Author,
            ["posts__title", "posts__category__parent__name", "posts__tags__name"],
        )
        assert select == set()
        # "posts" prefix is deduplicated away because longer paths extend it.
        assert prefetch == {"posts__category__parent", "posts__tags"}
