"""Routing read-only pages to a replica: ``VANTAGE["READ_DATABASE"] = "replica"``.

Lists, stats, charts, exports, global search, data-quality audits, dashboards and
scheduled reports are the queries an operator can make expensive. :func:`routed` points
their querysets at the replica alias; forms, record pages, actions and imports never go
through it and stay on the primary, so a record read right after a save is never stale.

A queryset is routed only when the request cannot write through it: a ``GET`` or
``HEAD``, and never a background job (its request says ``GET`` but its queryset is
handed to a bulk action). A scheduled report is read-only and says so explicitly.
"""

from __future__ import annotations

from django.db.models import QuerySet

READ_ONLY_ATTR = "vantage_read_only"


def alias() -> str | None:
    from vantage.conf import vantage_settings

    return vantage_settings.READ_DATABASE or None


def _read_only(request) -> bool:
    flagged = getattr(request, READ_ONLY_ATTR, None)
    if flagged is not None:
        return bool(flagged)
    from vantage.jobs import JobRequest

    return getattr(request, "method", None) in ("GET", "HEAD") and not isinstance(
        request, JobRequest
    )


def routed(queryset: QuerySet, request) -> QuerySet:
    """``queryset`` on the replica, or unchanged when unconfigured or unsafe to route."""
    db = alias()
    if db is None or queryset._db is not None or not _read_only(request):
        return queryset
    return queryset.using(db)
