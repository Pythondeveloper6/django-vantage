"""``ModelPanel.list_tabs``: normalisation, filtering, counts and checks."""

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.db.models import Q
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from tests.testapp.models import Author, Post
from vantage.panels import ListTab, ModelPanel
from vantage.sites import site

POST_LIST = "vantage:testapp-post-list"
DRAFT = Q(status="draft")
PUBLISHED = Q(status="published")


def panel(**attrs):
    return type("TestPanel", (ModelPanel,), attrs)(Post)


class TestNormalisation:
    def test_empty(self):
        assert panel().get_list_tabs() == []

    def test_two_tuple_derives_slug(self):
        got = panel(list_tabs=[("All", None), ("In review", DRAFT)]).get_list_tabs()
        assert got == [ListTab("all", "All", None), ListTab("in-review", "In review", DRAFT)]

    def test_three_tuple_and_instance(self):
        tab = ListTab("x", "X", DRAFT)
        got = panel(list_tabs=[("k", "K", None), tab]).get_list_tabs()
        assert [t.key for t in got] == ["k", "x"]

    def test_duplicates_and_unsluggable(self):
        p = panel(list_tabs=[("Open", None), ("open", DRAFT), ("Open", DRAFT), ("!!", None)])
        assert [t.key for t in p.get_list_tabs()] == ["open", "open-2", "open-3", "tab-3"]


@pytest.fixture
def tabbed(monkeypatch, client, db):
    client.force_login(User.objects.create_superuser("boss", "boss@example.com", "x"))
    author = Author.objects.create(name="Ada", email="ada@example.com")
    for i, status in enumerate(["draft", "draft", "review", "published"]):
        Post.objects.create(title=f"Post {i}", slug=f"p{i}", body="b", author=author, status=status)
    monkeypatch.setattr(
        site.get_panel(Post),
        "list_tabs",
        [("All", None), ("Drafts", DRAFT), ("Live", PUBLISHED), ("Review", Q(status="review"))],
    )
    return client


def titles(response):
    return sorted(o.title for o in response.context["page"].object_list)


class TestListView:
    def test_default_tab_shows_everything(self, tabbed):
        r = tabbed.get(reverse(POST_LIST))
        assert len(r.context["page"].object_list) == 4
        assert [t["key"] for t in r.context["list_tabs"] if t["active"]] == ["all"]
        assert b'aria-current="page"' in r.content

    def test_tab_filters(self, tabbed):
        r = tabbed.get(reverse(POST_LIST), {"_tab": "drafts"})
        assert titles(r) == ["Post 0", "Post 1"]
        assert [t["key"] for t in r.context["list_tabs"] if t["active"]] == ["drafts"]

    def test_unknown_tab_ignored(self, tabbed):
        r = tabbed.get(reverse(POST_LIST), {"_tab": "nope"})
        assert len(r.context["page"].object_list) == 4

    def test_counts_survive_active_tab_and_follow_search(self, tabbed):
        r = tabbed.get(reverse(POST_LIST), {"_tab": "live", "q": "Post"})
        assert {t["key"]: t["count"] for t in r.context["list_tabs"]} == {
            "all": 4,
            "drafts": 2,
            "live": 1,
            "review": 1,
        }

    def test_urls_preserve_params(self, tabbed):
        params = {"q": "Post", "sort": "title", "page": "1", "_tab": "live"}
        r = tabbed.get(reverse(POST_LIST), params)
        urls = {t["key"]: t["url"] for t in r.context["list_tabs"]}
        assert "_tab=drafts" in urls["drafts"] and "q=Post" in urls["drafts"]
        assert "sort=title" in urls["drafts"] and "page" not in urls["drafts"]
        assert "_tab" not in urls["all"] and "q=Post" in urls["all"]

    def test_four_tabs_one_aggregate(self, tabbed):
        with CaptureQueriesContext(connection) as ctx:
            tabbed.get(reverse(POST_LIST))
        aggregates = [q for q in ctx.captured_queries if q["sql"].upper().count("COUNT(") >= 4]
        assert len(aggregates) == 1

    def test_bad_predicate_fails_soft(self, tabbed, monkeypatch):
        monkeypatch.setattr(site.get_panel(Post), "list_tabs", [("All", None), ("Bad", Q(nope=1))])
        r = tabbed.get(reverse(POST_LIST))
        assert r.status_code == 200
        assert all(t["count"] is None for t in r.context["list_tabs"])


class TestChecks:
    def test_valid(self):
        assert panel(list_tabs=[("A", None), ("k", "B", DRAFT), ListTab("c", "C")]).check() == []

    @pytest.mark.parametrize(
        "bad",
        [
            [("only-label",)],
            [("A", "not-q")],
            [("k", "B", {"status": "x"})],
            ["str"],
            [("A", None, 1, 2)],
        ],
    )
    def test_malformed(self, bad):
        assert {e.id for e in panel(list_tabs=bad).check()} == {"vantage.E093"}
