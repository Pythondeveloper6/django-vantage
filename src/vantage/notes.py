"""Record-level internal staff notes.

A lightweight collaboration surface attached to any registered record's detail page.
Notes are scoped to ``(model._meta.label_lower, str(pk))`` and inherit the record's
``view`` permission and tenancy boundary: anyone who can view a record may read and
leave internal notes on it, while deletion is restricted to the note's author or a
superuser.
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, ProgrammingError
from django.utils.translation import gettext_lazy as _

from vantage import tenancy
from vantage.conf import vantage_settings
from vantage.models import RecordNote
from vantage.permissions import get_permissions

__all__ = [
    "MAX_NOTE_LENGTH",
    "add_note",
    "can_delete",
    "delete_note",
    "enabled",
    "notes_for",
]

#: Maximum length of a single internal note, in characters.
MAX_NOTE_LENGTH: int = 4000


def enabled() -> bool:
    """Whether record-level internal notes are enabled."""
    return bool(getattr(vantage_settings, "RECORD_NOTES", True))


def notes_for(model, pk):
    """Return notes for ``(model, pk)``, newest first, failing soft if unmigrated."""
    if model is None or pk is None:
        return []
    label = model._meta.label_lower
    try:
        return list(
            RecordNote.objects.filter(model_label=label, object_id=str(pk)).select_related("author")
        )
    except (OperationalError, ProgrammingError):
        return []


def add_note(request, panel, obj, body: str) -> RecordNote:
    """Validate, authorise and persist a new internal note on ``obj``."""
    text = (body or "").strip()
    if not text:
        raise ValidationError(_("Note cannot be empty."), code="empty")
    if len(text) > MAX_NOTE_LENGTH:
        raise ValidationError(
            _("Note cannot exceed %(limit)d characters.") % {"limit": MAX_NOTE_LENGTH},
            code="max_length",
        )

    permissions = get_permissions()
    if not permissions.has_model_perm(request, panel.model, "view"):
        raise PermissionDenied(
            _("You do not have permission to view %(records)s.")
            % {"records": panel.get_label_plural().lower()}
        )
    if not permissions.has_object_perm(request, panel.model, "view", obj):
        raise PermissionDenied(
            _("You do not have permission to view this %(model)s.")
            % {"model": panel.get_label().lower()}
        )

    if tenancy.enabled():
        tenancy.enforce(request, obj)

    user = getattr(request, "user", None)
    author = user if user is not None and getattr(user, "is_authenticated", False) else None
    note = RecordNote.objects.create(
        model_label=panel.model._meta.label_lower,
        object_id=str(obj.pk),
        author=author,
        body=text,
    )
    _announce(request, panel, obj, author)
    return note


def _announce(request, panel, obj, author) -> None:
    """Tell the channels that asked. The note's text is never sent: a chat room may hold
    people who cannot open the record."""
    from django.urls import NoReverseMatch, reverse

    from vantage.notifications import notify
    from vantage.sensitive import safe_str

    link = None
    try:
        opts = panel.model._meta
        path = reverse(f"vantage:{opts.app_label}-{opts.model_name}-detail", args=[obj.pk])
        link = request.build_absolute_uri(path) if request is not None else path
    except (NoReverseMatch, AttributeError):
        pass
    who = author.get_username() if author is not None else _("Someone")
    notify(
        "note.created",
        title=f"{_('New internal note')}: {panel.get_label()} {safe_str(obj)}",
        lines=[str(_("%(who)s added a note.") % {"who": who})],
        link=link,
        model=panel.model,
    )


def can_delete(request, note: RecordNote) -> bool:
    """True when ``request.user`` is a superuser or the note's original author."""
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    return note.author_id is not None and note.author_id == user.pk


def delete_note(request, note: RecordNote) -> None:
    """Delete ``note`` after verifying :func:`can_delete`."""
    if not can_delete(request, note):
        raise PermissionDenied(_("You do not have permission to delete this note."))
    note.delete()
