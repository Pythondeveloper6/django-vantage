"""``ModelPanel.show_when``: conditional fields, enforced on the server as well."""

import json

import pytest

from tests.testapp.models import Post
from vantage.panel_checks import ModelPanelChecks
from vantage.panels import ModelPanel
from vantage.widgets import build_form_class


class PostPanel(ModelPanel):
    fields = ["title", "summary", "status", "featured"]
    show_when = {
        "summary": {"status": ["review", "published"]},
        "title": {"featured": True},
    }


def _form(**data):
    return build_form_class(PostPanel(Post))(data=data)


def test_rules_are_normalised():
    assert PostPanel(Post).get_show_when() == {
        "summary": {"status": ["review", "published"]},
        "title": {"featured": ["true"]},
    }


def test_widget_carries_the_rule_for_the_script():
    form = build_form_class(PostPanel(Post))()
    assert json.loads(form.fields["summary"].widget.attrs["data-vantage-show-when"]) == {
        "status": ["review", "published"]
    }


def test_a_hidden_required_field_is_not_demanded():
    # title is required, but it only applies to featured posts.
    form = _form(status="draft", summary="")
    assert form.is_valid(), form.errors


def test_a_visible_required_field_is_still_demanded():
    form = _form(status="draft", featured="on", title="")
    assert not form.is_valid()
    assert "title" in form.errors


@pytest.mark.django_db
def test_check_rejects_unknown_fields_and_self_reference():
    class Bad(ModelPanel):
        show_when = {"nope": {"status": "x"}, "title": {"title": "x"}}

    messages = [e.msg for e in ModelPanelChecks().check(Bad(Post))]
    assert any("nope" in m for m in messages)
    assert any("itself" in m for m in messages)
