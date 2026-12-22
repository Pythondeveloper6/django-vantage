"""Ending someone's sign-ins: offboarding, or a stolen laptop.

Django keeps no index from user to session, so this walks the unexpired database
sessions and decodes each. That is fine for a panel's few hundred staff sessions and is
the honest cost of not adding a table; it does not scale to millions of visitor
sessions, which is why it is a deliberate action and not something a page does.
"""

from __future__ import annotations

from collections.abc import Iterable
from importlib import import_module

from django.conf import settings
from django.utils import timezone

DB_ENGINES = (
    "django.contrib.sessions.backends.db",
    "django.contrib.sessions.backends.cached_db",
)


class SessionsUnsupported(Exception):
    """Sessions are not stored in the database, so they cannot be searched by user."""


def revoke_user_sessions(user_pks: Iterable, *, keep_key: str | None = None) -> int:
    """Delete every live session belonging to ``user_pks``, except ``keep_key``."""
    if (
        "django.contrib.sessions" not in settings.INSTALLED_APPS
        or settings.SESSION_ENGINE not in DB_ENGINES
    ):
        raise SessionsUnsupported(
            "Signing someone out needs database-backed sessions "
            "(django.contrib.sessions with the db or cached_db engine)."
        )
    from django.contrib.sessions.models import Session

    wanted = {str(pk) for pk in user_pks}
    if not wanted:
        return 0
    store = import_module(settings.SESSION_ENGINE).SessionStore
    ended = 0
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        if session.session_key == keep_key:
            continue
        if str(session.get_decoded().get("_auth_user_id")) in wanted:
            store(session.session_key).delete()
            ended += 1
    return ended
