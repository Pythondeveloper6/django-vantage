"""``ModelPanel.row_style``: first matching rule tints the row."""

import pytest
from django.db.models import Q

from tests.testapp.models import Post
from vantage.panel_checks import ModelPanelChecks
from vantage.panels import ModelPanel
from vantage.views import ListView

pytestmark = pytest.mark.django_db


class StyledPanel(ModelPanel):
    row_style = [
        (Q(status="draft", featured=True), "warning"),
        (Q(status="draft"), "danger"),
        (Q(status="published"), "success"),
    ]


@pytest.fixture
def posts():
    from tests.testapp.models import Author

    author = Author.objects.create(name="Ada", email="ada@example.com")
    make = lambda slug, **kw: Post.objects.create(  # noqa: E731
        title=slug, slug=slug, body="b", author=author, **kw
    )
    return {
        "featured_draft": make("a", status="draft", featured=True),
        "draft": make("b", status="draft"),
        "published": make("c", status="published"),
        "review": make("d", status="review"),
    }


def test_the_first_matching_rule_wins_and_unmatched_rows_get_none(posts):
    tones = ListView.row_tones(StyledPanel(Post), list(posts.values()))
    assert tones[posts["featured_draft"].pk] == "warning"
    assert tones[posts["draft"].pk] == "danger"
    assert tones[posts["published"].pk] == "success"
    assert posts["review"].pk not in tones


def test_no_rules_means_no_queries(posts, django_assert_num_queries):
    with django_assert_num_queries(0):
        assert ListView.row_tones(ModelPanel(Post), list(posts.values())) == {}


def test_check_rejects_bad_rules_and_sensitive_fields():
    class Bad(ModelPanel):
        row_style = [("not a Q", "danger"), (Q(status="x"), "purple"), (Q(slug="x"), "info")]
        sensitive_fields = ["slug"]

    messages = [e.msg for e in ModelPanelChecks().check(Bad(Post))]
    assert sum("row_style" in m for m in messages) >= 3
    assert any("sensitive" in m for m in messages)
