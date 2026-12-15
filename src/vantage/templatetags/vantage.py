"""Template helpers.

Icons are inlined rather than fetched. A strict CSP is normal in an admin panel, an
icon font is a render-blocking request for something that must not flash, and an
external sprite is one more thing to serve. The set is deliberately small: every icon
here is used, and adding one is a deliberate act.
"""

from __future__ import annotations

from django import template
from django.templatetags.static import static
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()

#: Lucide path data (MIT). Rendered inside a shared 24×24 stroked <svg>.
ICONS: dict[str, str] = {
    "box": '<path d="m7.5 4.27 9 5.15"/><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',
    "layout-dashboard": '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
    "menu": '<path d="M4 12h16"/><path d="M4 6h16"/><path d="M4 18h16"/>',
    "moon": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
    "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "file-text": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M16 13H8"/><path d="M16 17H8"/><path d="M10 9H8"/>',
    "shopping-cart": '<circle cx="8" cy="21" r="1"/><circle cx="19" cy="21" r="1"/><path d="M2.05 2.05h2l2.66 12.42a2 2 0 0 0 2 1.58h9.78a2 2 0 0 0 1.95-1.57l1.65-7.43H5.12"/>',
    "tag": '<path d="M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".5" fill="currentColor"/>',
    "message-square": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    "image": '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>',
    "folder": '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
    "archive": '<rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/>',
    "shield": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>',
    "trending-up": '<path d="M16 7h6v6"/><path d="m22 7-8.5 8.5-5-5L2 17"/>',
    "trending-down": '<path d="M16 17h6v-6"/><path d="m22 17-8.5-8.5-5 5L2 7"/>',
    "mail": '<rect width="20" height="16" x="2" y="4" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>',
    "send": '<path d="M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z"/><path d="m21.854 2.147-10.94 10.939"/>',
    "share-2": '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.59 13.51 6.83 3.98"/><path d="m15.41 6.51-6.82 3.98"/>',
    "upload": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/>',
    "download": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/>',
    "database": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5V19A9 3 0 0 0 21 19V5"/><path d="M3 12A9 3 0 0 0 21 12"/>',
    "activity": '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
    "sliders": '<line x1="4" x2="4" y1="21" y2="14"/><line x1="4" x2="4" y1="10" y2="3"/><line x1="12" x2="12" y1="21" y2="12"/><line x1="12" x2="12" y1="8" y2="3"/><line x1="20" x2="20" y1="21" y2="16"/><line x1="20" x2="20" y1="12" y2="3"/><line x1="2" x2="6" y1="14" y2="14"/><line x1="10" x2="14" y1="8" y2="8"/><line x1="18" x2="22" y1="16" y2="16"/>',
    # Lucide's rotate-ccw: the conventional undo arrow, and the trash's Restore button.
    "rotate-ccw": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "plus": '<path d="M5 12h14"/><path d="M12 5v14"/>',
    "pencil": '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/>',
    "trash": '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
    "filter": '<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>',
    # The list-view switcher's marks: table, board, calendar, map.
    "table": '<path d="M12 3v18"/><rect width="18" height="18" x="3" y="3" rx="2"/>'
    '<path d="M3 9h18"/><path d="M3 15h18"/>',
    "kanban": '<path d="M6 5v11"/><path d="M12 5v6"/><path d="M18 5v14"/>',
    "calendar": '<path d="M8 2v4"/><path d="M16 2v4"/><rect width="18" height="18" x="3" y="4" rx="2"/>'
    '<path d="M3 10h18"/>',
    "map-pin": '<path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 '
    '20.193 4 14.993 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/>',
    "chevron-left": '<path d="m15 18-6-6 6-6"/>',
}

SVG = (
    '<svg class="{}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true" focusable="false">{}</svg>'
)


@register.simple_tag(name="icon")
def icon_tag(name: str | None, **attrs) -> str:
    """``{% icon "search" %}`` or ``{% icon "box" class="v-empty-icon" %}``.

    ``class`` arrives through ``**attrs`` because it is a Python reserved word and
    cannot be a named parameter.

    An unknown name falls back to a generic mark rather than raising: a missing icon
    should never take a page down.
    """
    paths = ICONS.get(name or "", ICONS["box"])
    # ``paths`` comes from the module's own ICONS table, never from input.
    return format_html(SVG, attrs.get("class", ""), mark_safe(paths))  # noqa: S308


@register.filter
def is_current(item, path: str) -> bool:
    """Whether a nav item covers the request path."""
    return item.is_current(path)


@register.simple_tag(takes_context=True, name="querystring_replace")
def querystring_replace(context, **kwargs) -> str:
    """Rebuild the query string with some parameters changed.

    Preserving the rest is what keeps a filtered, searched view intact when the user
    pages through it — losing it is the classic pagination bug.
    """
    request = context.get("request")
    params = request.GET.copy() if request else {}
    for key, value in kwargs.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = value
    return params.urlencode() if hasattr(params, "urlencode") else ""


@register.filter(name="dict_get")
def dict_get(mapping, key):
    """``{{ summary|dict_get:column.name }}`` — the template language has no subscript."""
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.simple_tag(name="asset")
def asset_tag(path) -> str:
    """A branding asset, from either configuration source.

    ``LOGO`` may be a static path written in ``settings.py`` or a media URL the
    database layer already resolved. ``{% static %}`` mangles the second kind —
    ``/media/vantage/logo.svg`` becomes ``/static/media/vantage/logo.svg`` — so
    anything already resolved passes straight through.
    """
    text = str(path or "")
    if not text or text.startswith(("/", "//", "http://", "https://", "data:")):
        return text
    return static(text)


@register.filter(name="undo_offer")
def undo_offer(message):
    """The undo a toast's message carries, as ``{"token", "remaining"}``, or ``None``.

    ``None`` once the window has passed, so a toast rendered late — a slow redirect, a
    page reopened from history — shows no button that would only answer "too late".
    """
    from vantage.undo import offer_from_message

    return offer_from_message(message)


@register.filter(name="record_label")
def record_label(obj) -> str:
    """``str(obj)``, unless it would print one of the record's sensitive values.

    For templates that name a record in a heading, a confirmation sentence or an
    ``aria-label``. See :func:`vantage.sensitive.safe_str`.
    """
    from vantage.sensitive import safe_str

    return safe_str(obj)


@register.simple_tag(name="record_notes_enabled")
def record_notes_enabled() -> bool:
    """Whether record-level internal notes are enabled."""
    from vantage import notes

    return notes.enabled()


@register.simple_tag(name="record_notes_for")
def record_notes_for(obj) -> list:
    """Return internal notes attached to ``obj``, newest first."""
    if obj is None or getattr(obj, "pk", None) is None:
        return []
    from vantage import notes

    return notes.notes_for(type(obj), obj.pk)


@register.simple_tag(takes_context=True, name="can_delete_note")
def can_delete_note(context, note) -> bool:
    """Whether the current request's user may delete ``note``."""
    request = context.get("request")
    if request is None or note is None:
        return False
    from vantage import notes

    return notes.can_delete(request, note)
