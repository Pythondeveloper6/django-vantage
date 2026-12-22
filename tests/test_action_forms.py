"""``@action(form=...)``: parameters asked for, validated and passed to the action."""

import json

import pytest
from django.contrib.auth.models import User
from django.urls import reverse

from tests.testapp.models import Archive
from vantage.actions import params_from_json

LIST = "vantage:testapp-archive-list"


@pytest.fixture
def boss(client, db):
    client.force_login(User.objects.create_superuser("boss", "b@example.com", "x"))
    return client


@pytest.fixture
def rows(db):
    return [Archive.objects.create(title=f"A{i}") for i in range(3)]


def _post(client, rows, **extra):
    data = {"action": "retitle", "selected": [r.pk for r in rows], **extra}
    return client.post(reverse(LIST), data)


def _titles():
    return set(Archive.objects.values_list("title", flat=True))


def test_form_step_is_shown_first_and_nothing_runs(boss, rows):
    response = _post(boss, rows)
    assert response.status_code == 200
    assert b'name="params-suffix"' in response.content
    assert _titles() == {"A0", "A1", "A2"}


def test_invalid_params_rerender_with_errors_and_run_nothing(boss, rows):
    response = _post(boss, rows, confirmed="1", **{"params-suffix": ""})
    assert response.status_code == 200
    assert b"This field is required" in response.content
    assert _titles() == {"A0", "A1", "A2"}


def test_valid_params_reach_the_action(boss, rows):
    response = _post(boss, rows, confirmed="1", **{"params-suffix": "x", "params-shout": "on"})
    assert response.status_code == 302
    assert _titles() == {"A0X", "A1X", "A2X"}


def test_json_params_map_to_prefixed_fields():
    raw = params_from_json({"suffix": "x", "shout": True, "skip": False, "none": None})
    assert raw == {"params-suffix": ["x"], "params-shout": ["on"]}


def test_api_validates_and_passes_params(boss, rows):
    url = reverse(
        "vantage:api-action-run",
        kwargs={"app_label": "testapp", "model_name": "archive", "action_name": "retitle"},
    )
    body = {"ids": [r.pk for r in rows]}
    bad = boss.post(url, json.dumps({**body, "params": {}}), content_type="application/json")
    assert bad.status_code == 422
    assert "suffix" in bad.json()["errors"]
    ok = boss.post(
        url, json.dumps({**body, "params": {"suffix": "z"}}), content_type="application/json"
    )
    assert ok.status_code == 200, ok.content
    assert _titles() == {"A0z", "A1z", "A2z"}
