"""The note and import notification events: counts and labels, never content."""

# ruff: noqa: F811 - fixtures are imported and requested by name.

import pytest
from django.contrib.auth.models import User
from django.test import RequestFactory

from tests.test_notifications import channels, posted  # noqa: F401
from tests.testapp.models import Author
from vantage import importer, notes
from vantage.importer import ImportResult
from vantage.panels import ModelPanel

pytestmark = pytest.mark.django_db

CHAT = "https://hooks.example.com/T/1"


def _config(*events):
    return {"ops": {"type": "slack", "url": CHAT, "events": list(events)}}


def test_a_note_announces_who_and_where_but_never_the_text(
    channels, posted, django_capture_on_commit_callbacks
):
    channels(**_config("note.created"))
    author = Author.objects.create(name="Ada", email="ada@example.com")
    user = User.objects.create_user("nina", "n@example.com", "x")
    request = RequestFactory().post("/")
    request.user = user
    with django_capture_on_commit_callbacks(execute=True):
        notes._announce(request, ModelPanel(Author), author, user)
    ((url, payload),) = posted.calls
    assert url == CHAT
    assert "nina added a note" in payload["text"]
    assert "New internal note" in payload["text"]


def test_a_clean_import_is_completed_and_a_partial_one_failed(
    channels, posted, django_capture_on_commit_callbacks
):
    channels(**_config("import.completed", "import.failed"))
    request = RequestFactory().post("/")
    panel = ModelPanel(Author)
    with django_capture_on_commit_callbacks(execute=True):
        importer._announce(panel, request, ImportResult(dry_run=False, created=3))
        importer._announce(panel, request, ImportResult(dry_run=False, created=2, failed=1))
    texts = [payload["text"] for _url, payload in posted.calls]
    assert "Import finished:" in texts[0] and "3 created" in texts[0]
    assert "Import finished with errors" in texts[1] and "1 failed" in texts[1]


def test_channels_only_receive_the_events_they_asked_for(
    channels, posted, django_capture_on_commit_callbacks
):
    channels(**_config("job.failed"))
    with django_capture_on_commit_callbacks(execute=True):
        importer._announce(
            ModelPanel(Author), RequestFactory().post("/"), ImportResult(dry_run=False)
        )
    assert posted.calls == []
