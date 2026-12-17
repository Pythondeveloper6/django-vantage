"""``CustomFilter``: declarative panel-defined filters beside field-path strings."""

import pytest
from django.db.models import Count, Q
from django.test import RequestFactory

from tests.testapp.models import Author, Post
from vantage.filters import (
    CustomFilter,
    FacetCost,
    apply_facet_counts,
    apply_filters,
    build_filters,
)
from vantage.panels import ModelPanel


class Tier(CustomFilter):
    title = "Tier"
    parameter_name = "tier"

    def lookups(self, request, panel):
        return [("hot", "Hot"), ("cold", "Cold")]

    def predicate(self, value):
        return Q(view_count__gte=10) if value == "hot" else Q(view_count__lt=10)


class MultiTier(Tier):
    parameter_name = "tiers"
    multi = True


class Prolific(CustomFilter):
    parameter_name = "prolific_author"
    seen: list = []

    def lookups(self, request, panel):
        return [("yes", "Prolific")]

    def queryset(self, request, queryset, value):
        Prolific.seen.append(value)
        ids = (
            Author.objects.annotate(n=Count("posts")).filter(n__gte=2).values_list("pk", flat=True)
        )
        return queryset.filter(author_id__in=ids)


def req(query=""):
    return RequestFactory().get(f"/?{query}")


def panel_for(*list_filter):
    return type("P", (ModelPanel,), {"list_filter": list(list_filter)})(Post)


@pytest.fixture
def posts(db):
    a = Author.objects.create(name="A", email="a@example.com")
    b = Author.objects.create(name="B", email="b@example.com")
    for i, (author, views) in enumerate([(a, 20), (a, 30), (b, 1)]):
        Post.objects.create(title=f"p{i}", slug=f"p{i}", body="x", author=author, view_count=views)


def run(panel, query):
    filters = build_filters(panel, req(query))
    slugs = sorted(apply_filters(Post.objects.all(), filters).values_list("slug", flat=True))
    return filters, slugs


class TestPredicateFilter:
    def test_single_select_filters(self, posts):
        _, slugs = run(panel_for(Tier), "tier=hot")
        assert slugs == ["p0", "p1"]

    def test_mixes_with_paths_and_keeps_order(self, posts):
        filters = build_filters(panel_for("status", Tier), req())
        assert [type(f).__name__ for f in filters] == ["ChoiceFilter", "Tier"]

    def test_instance_accepted(self, posts):
        _, slugs = run(panel_for(Tier()), "tier=cold")
        assert slugs == ["p2"]

    def test_single_select_keeps_first_value_only(self, posts):
        filters, slugs = run(panel_for(Tier), "tier=hot&tier=cold")
        assert filters[0].values == ["hot"]
        assert slugs == ["p0", "p1"]

    def test_multi_select_ors_values(self, posts):
        _, slugs = run(panel_for(MultiTier), "tiers=hot&tiers=cold")
        assert slugs == ["p0", "p1", "p2"]

    def test_facet_counts_are_cheap_and_one_query(self, posts, django_assert_num_queries):
        filters = build_filters(panel_for(Tier), req())
        assert filters[0].cost is FacetCost.CHEAP
        with django_assert_num_queries(1):
            apply_facet_counts(filters, Post.objects.all())
        assert {c.value: c.count for c in filters[0].choices()} == {"hot": 2, "cold": 1}

    def test_active_multi_counts_exclude_own_predicate(self, posts):
        filters = build_filters(panel_for(MultiTier), req("tiers=hot"))
        apply_facet_counts(filters, Post.objects.all())
        assert {c.value: c.count for c in filters[0].choices()} == {"hot": 2, "cold": 1}

    def test_badge_state_and_title(self, posts):
        (filt,) = build_filters(panel_for(Tier), req("tier=hot"))
        assert filt.is_active
        assert filt.label == "Tier"
        assert [c.selected for c in filt.choices()] == [True, False]
        assert filt.expected_parameters() == ["tier"]

    def test_title_falls_back_to_parameter_name(self):
        (filt,) = build_filters(panel_for(Prolific), req())
        assert filt.label == "Prolific author"

    def test_unknown_value_is_dropped(self, posts):
        filters, slugs = run(panel_for(Tier), "tier=%27%3B--&tier=")
        assert filters[0].values == []
        assert not filters[0].is_active
        assert len(slugs) == 3


class TestQuerysetFilter:
    def test_applies_with_subquery(self, posts):
        Prolific.seen = []
        _, slugs = run(panel_for(Prolific), "prolific_author=yes")
        assert slugs == ["p0", "p1"]
        assert Prolific.seen == ["yes"]

    def test_never_counted(self, posts, django_assert_num_queries):
        filters = build_filters(panel_for(Prolific), req())
        assert filters[0].cost is FacetCost.NEVER
        with django_assert_num_queries(0):
            apply_facet_counts(filters, Post.objects.all())
        assert all(c.count is None for c in filters[0].choices())

    def test_hostile_value_never_reaches_queryset(self, posts):
        Prolific.seen = []
        _, slugs = run(panel_for(Prolific), "prolific_author=1%29%20OR%201=1")
        assert Prolific.seen == []
        assert len(slugs) == 3


class TestChecks:
    def test_valid_custom_filter_passes(self):
        assert panel_for("status", Tier, Prolific).check() == []

    def test_missing_parameter_name(self):
        class Bad(Tier):
            parameter_name = ""

        assert [e.id for e in panel_for(Bad).check()] == ["vantage.E022"]

    def test_collision(self):
        class Dup(Tier):
            pass

        status = type("S", (Tier,), {"parameter_name": "status"})
        assert [e.id for e in panel_for(Tier, Dup).check()] == ["vantage.E023"]
        assert [e.id for e in panel_for("status", status).check()] == ["vantage.E023"]
