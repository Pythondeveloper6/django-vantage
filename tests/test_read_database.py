"""``VANTAGE["READ_DATABASE"]``: read-only pages use the replica, writers never do."""

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from django.test import override_settings

from tests.testapp.models import Archive
from vantage.conf import vantage_settings
from vantage.jobs import JobRequest
from vantage.readdb import routed


def _request(method):
    request = HttpRequest()
    request.method = method
    return request


@pytest.fixture
def replica(db):
    # "default" doubles as the replica: routing is about the alias, not the server.
    with override_settings(VANTAGE={"READ_DATABASE": "default"}):
        vantage_settings.reset()
        yield
    vantage_settings.reset()


def test_unconfigured_leaves_the_queryset_alone(db):
    assert routed(Archive.objects.all(), _request("GET"))._db is None


def test_get_and_head_are_routed(replica):
    for method in ("GET", "HEAD"):
        assert routed(Archive.objects.all(), _request(method))._db == "default"


def test_writing_requests_are_never_routed(replica):
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert routed(Archive.objects.all(), _request(method))._db is None


def test_a_bulk_action_job_is_not_routed_even_though_it_says_get(replica):
    job = JobRequest(user=None)
    assert job.method == "GET"
    assert routed(Archive.objects.all(), job)._db is None


def test_a_scheduled_report_is_routed(replica):
    job = JobRequest(user=None)
    job.vantage_read_only = True
    assert routed(Archive.objects.all(), job)._db == "default"


def test_an_explicit_using_is_respected(replica):
    qs = Archive.objects.using("elsewhere")
    assert routed(qs, _request("GET"))._db == "elsewhere"


def test_unknown_alias_is_rejected(db):
    with override_settings(VANTAGE={"READ_DATABASE": "nope"}):
        vantage_settings.reset()
        with pytest.raises(ImproperlyConfigured, match="READ_DATABASE"):
            vantage_settings.READ_DATABASE  # noqa: B018
    vantage_settings.reset()
