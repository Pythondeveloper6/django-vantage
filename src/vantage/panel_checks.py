"""Validation for user-written :class:`~vantage.panels.ModelPanel` subclasses.

Separated from the panel class itself so a project can subclass ``ModelPanelChecks``
and point its own panel base class at it — the same extension seam
``django.contrib.admin`` exposes through ``checks_class``.

A bad field path should fail ``manage.py check``, not raise ``FieldError`` deep inside
a query at request time.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.checks import Error, Warning
from django.db import models

from vantage.introspection import resolve_path

if TYPE_CHECKING:
    from vantage.panels import ModelPanel

#: Attributes removed from ``ModelPanel``, mapped to what replaced them. Setting one
#: is an error rather than a no-op — a panel that quietly ignores what you wrote is
#: precisely the problem these removals were addressing.
REMOVED_ATTRIBUTES: dict[str, str] = {
    "permissions": (
        "Access is resolved in one place. Define has_view_permission / "
        "has_add_permission / has_change_permission / has_delete_permission on the "
        "panel, or point VANTAGE['PERMISSIONS'] at a PanelPermissions subclass."
    ),
}


def _custom_filter_class(entry):
    from vantage.filters import CustomFilter

    if isinstance(entry, CustomFilter):
        return type(entry)
    if isinstance(entry, type) and issubclass(entry, CustomFilter):
        return entry
    return None


def _q_fields(q) -> set[str]:
    """The first path segment of every lookup inside a ``Q``."""
    names: set[str] = set()
    for child in q.children:
        if isinstance(child, tuple):
            names.add(str(child[0]).split("__")[0])
        elif hasattr(child, "children"):
            names |= _q_fields(child)
    return names


class ModelPanelChecks:
    """Validates the declarative attributes of one panel."""

    def check(self, panel: ModelPanel, **kwargs) -> list[Error]:
        return [
            *self._check_list_display(panel),
            *self._check_path_attr(panel, "list_filter", "vantage.E011"),
            *self._check_custom_filters(panel),
            *self._check_list_tabs(panel),
            *self._check_show_when(panel),
            *self._check_row_style(panel),
            *self._check_path_attr(panel, "list_search", "vantage.E012"),
            *self._check_ordering(panel),
            *self._check_list_link(panel),
            *self._check_list_editable(panel),
            *self._check_layout(panel),
            *self._check_list_select_related(panel),
            *self._check_related_tabs(panel),
            *self._check_data_quality(panel),
            *self._check_undo(panel),
            *self._check_history(panel),
            *self._check_removed(panel),
            *self._check_list_views(panel),
            *self._check_sensitive_fields(panel),
            *self._check_sensitive_lookups(panel),
            *self._check_requires_approval(panel),
            *self._check_field_permissions(panel),
            *self._check_widget_overrides(panel),
            *self._check_read_only(panel),
            *self._check_agent_attributes(panel),
        ]

    # ── helpers ─────────────────────────────────────────────────────────────

    def _resolves(self, panel: ModelPanel, path: str) -> bool:
        """Whether ``path`` names something the panel can actually render.

        A field path, a method on the panel, or an attribute on the model all count —
        only a name that matches none of those is an error.
        """
        if resolve_path(panel.model, path):
            return True
        if callable(getattr(panel, path, None)):
            return True
        return hasattr(panel.model, path)

    def _error(self, panel: ModelPanel, attr: str, value: str, ident: str) -> Error:
        return Error(
            f"{attr!r} refers to {value!r}, which is not a field on "
            f"{panel.opts.label}, an attribute of it, or a method on "
            f"{type(panel).__name__}.",
            obj=type(panel),
            id=ident,
        )

    # ── individual checks ───────────────────────────────────────────────────

    def _check_list_display(self, panel: ModelPanel) -> list[Error]:
        if panel.list_display is None:
            return []
        return [
            self._error(panel, "list_display", entry, "vantage.E010")
            for entry in panel.list_display
            if not self._resolves(panel, entry)
        ]

    def _check_path_attr(self, panel: ModelPanel, attr: str, ident: str) -> list[Error]:
        """Validate an attribute whose entries must be real model field paths.

        Unlike ``list_display``, these are fed to the ORM, so a panel method is not an
        acceptable value — it cannot be filtered or searched on in SQL.
        """
        value = getattr(panel, attr, None)
        if value is None:
            return []
        return [
            Error(
                f"{attr!r} refers to {entry!r}, which is not a field path on {panel.opts.label}.",
                hint="Only real model fields can be used here; they are resolved in SQL.",
                obj=type(panel),
                id=ident,
            )
            for entry in value
            if not (attr == "list_filter" and _custom_filter_class(entry))
            and not resolve_path(panel.model, str(entry).lstrip("^=@"))
        ]

    def _check_list_tabs(self, panel: ModelPanel) -> list[Error]:
        """Each tab is ``(label, Q | None)``, ``(key, label, Q | None)`` or a ``ListTab``."""
        from django.db.models import Q

        from vantage.panels import ListTab

        declared = getattr(panel, "list_tabs", None) or ()
        if isinstance(declared, str) or not isinstance(declared, list | tuple):
            return [
                self._tab_error(panel, f"'list_tabs' must be a list of tabs; got {declared!r}.")
            ]
        errors = []
        for entry in declared:
            if isinstance(entry, ListTab):
                predicate, label = entry.predicate, entry.label
            elif isinstance(entry, tuple) and len(entry) in (2, 3):
                predicate, label = entry[-1], entry[-2]
            else:
                errors.append(self._tab_error(panel, f"'list_tabs' entry {entry!r} is malformed."))
                continue
            if predicate is not None and not isinstance(predicate, Q):
                errors.append(
                    self._tab_error(panel, f"'list_tabs' entry {entry!r} needs a Q or None.")
                )
            elif not label:
                errors.append(self._tab_error(panel, f"'list_tabs' entry {entry!r} has no label."))
        return errors

    def _check_row_style(self, panel: ModelPanel) -> list[Error]:
        """Each rule is ``(Q, tone)``, and a Q must not look inside a sensitive field."""
        from django.db.models import Q

        tones = {"danger", "warning", "success", "info", "muted"}
        declared = getattr(panel, "row_style", None) or ()
        if isinstance(declared, str) or not isinstance(declared, list | tuple):
            return [self._row_style_error(panel, "'row_style' must be a list of (Q, tone).")]
        sensitive = panel.get_sensitive_fields()
        errors = []
        for entry in declared:
            if not (isinstance(entry, tuple | list) and len(entry) == 2):
                errors.append(
                    self._row_style_error(panel, f"'row_style' entry {entry!r} is malformed.")
                )
                continue
            q, tone = entry
            if not isinstance(q, Q) or tone not in tones:
                errors.append(
                    self._row_style_error(
                        panel,
                        f"'row_style' entry {entry!r} needs a Q and one of {sorted(tones)}.",
                    )
                )
            elif leaked := sorted(_q_fields(q) & set(sensitive)):
                errors.append(
                    self._row_style_error(
                        panel,
                        f"'row_style' tests sensitive field(s) {leaked}; a row colour would "
                        "reveal what the mask hides.",
                    )
                )
        return errors

    @staticmethod
    def _row_style_error(panel: ModelPanel, message: str) -> Error:
        return Error(
            message,
            hint='Use [(Q(status="overdue"), "danger")].',
            obj=type(panel),
            id="vantage.E099",
        )

    def _check_show_when(self, panel: ModelPanel) -> list[Error]:
        """Every field named in ``show_when`` must be a real field, and not its own trigger."""
        declared = getattr(panel, "show_when", None) or {}
        if not isinstance(declared, dict):
            return [self._show_when_error(panel, "'show_when' must be a dict of rules.")]
        errors = []
        for target, rule in declared.items():
            if not isinstance(rule, dict) or not rule:
                errors.append(
                    self._show_when_error(
                        panel, f"'show_when' rule for {target!r} must be a non-empty dict."
                    )
                )
                continue
            for name in (target, *rule):
                if name == target and name in rule:
                    errors.append(
                        self._show_when_error(panel, f"{target!r} cannot depend on itself.")
                    )
                elif not resolve_path(panel.model, str(name)):
                    errors.append(
                        self._show_when_error(
                            panel, f"'show_when' refers to {name!r}, which is not a field."
                        )
                    )
        return errors

    @staticmethod
    def _show_when_error(panel: ModelPanel, message: str) -> Error:
        return Error(
            message,
            hint='Use {"field": {"other_field": "value"}} with real model fields.',
            obj=type(panel),
            id="vantage.E098",
        )

    @staticmethod
    def _tab_error(panel: ModelPanel, message: str) -> Error:
        return Error(
            message,
            hint="Use (label, Q | None), (key, label, Q | None) or ListTab(...).",
            obj=type(panel),
            id="vantage.E093",
        )

    def _check_custom_filters(self, panel: ModelPanel) -> list[Error]:
        """A custom filter needs a unique query-string key to own."""
        errors = []
        seen: set[str] = set()
        for entry in getattr(panel, "list_filter", None) or ():
            cls = _custom_filter_class(entry)
            if cls is None:
                if isinstance(entry, str):
                    seen.add(entry)
                continue
            name = cls.parameter_name
            if not name or not isinstance(name, str):
                errors.append(
                    Error(
                        f"Custom filter {cls.__name__} in 'list_filter' has no parameter_name.",
                        hint="Set parameter_name to the query-string key it should own.",
                        obj=type(panel),
                        id="vantage.E022",
                    )
                )
            elif name in seen:
                errors.append(
                    Error(
                        f"Custom filter {cls.__name__} reuses parameter_name {name!r}, "
                        "already taken by another filter.",
                        obj=type(panel),
                        id="vantage.E023",
                    )
                )
            else:
                seen.add(name)
        return errors

    def _check_ordering(self, panel: ModelPanel) -> list[Error]:
        if panel.ordering is None:
            return []
        errors = []
        for entry in panel.ordering:
            path = str(entry).lstrip("-")
            if path == "?":
                continue
            if not resolve_path(panel.model, path):
                errors.append(
                    Error(
                        f"'ordering' refers to {entry!r}, which is not a field path on "
                        f"{panel.opts.label}.",
                        obj=type(panel),
                        id="vantage.E013",
                    )
                )
        return errors

    def _check_list_link(self, panel: ModelPanel) -> list[Error]:
        """The linked column has to be a column that is actually displayed."""
        if panel.list_link is None or panel.list_display is None:
            return []
        if panel.list_link in panel.list_display:
            return []
        return [
            Error(
                f"'list_link' is {panel.list_link!r}, which is not in 'list_display'.",
                hint="The column that opens the record must be one of the shown columns.",
                obj=type(panel),
                id="vantage.E014",
            )
        ]

    def _check_layout(self, panel: ModelPanel) -> list[Error]:
        """A field named in a layout but absent from the model.

        Left unchecked this renders a form quietly missing a field, which is found
        weeks later by a confused user rather than at startup.
        """
        if panel.layout is None:
            return []
        from vantage.layout import check_layout
        from vantage.widgets import infer_form_fields

        try:
            available = infer_form_fields(panel.model)
        except Exception:
            return []

        return [
            Error(
                f"'layout' refers to {name!r}, which is not a field on {panel.opts.label}.",
                obj=type(panel),
                id="vantage.E017",
            )
            for name in check_layout(panel, available)
        ]

    def _check_list_editable(self, panel: ModelPanel) -> list[Error]:
        """A column cannot be both a link and an editable input.

        ``django.contrib.admin`` enforces the same rule, and for the same reason: the
        cell has to be one or the other.
        """
        if not panel.list_editable:
            return []
        errors = []
        for entry in panel.list_editable:
            if not resolve_path(panel.model, entry):
                errors.append(
                    Error(
                        f"'list_editable' refers to {entry!r}, which is not a field on "
                        f"{panel.opts.label}.",
                        obj=type(panel),
                        id="vantage.E015",
                    )
                )
            elif entry == panel.list_link:
                errors.append(
                    Error(
                        f"{entry!r} is in both 'list_editable' and 'list_link'.",
                        hint="A column can be an editable input or a link, not both.",
                        obj=type(panel),
                        id="vantage.E016",
                    )
                )
        return errors

    # ── attributes that were wired or withdrawn ─────────────────────────────

    def _check_list_select_related(self, panel: ModelPanel) -> list[Error]:
        """Every declared join must resolve, and must be joinable.

        The optimiser derives these from what the page renders, so anything set here
        is an addition on top. A path that cannot be joined would raise ``FieldError``
        deep inside the list query, which is exactly the class of failure the checks
        exist to move to startup.
        """
        declared = panel.list_select_related
        if not declared:
            return []

        errors: list[Error] = []
        for path in declared:
            hops = resolve_path(panel.model, str(path))
            if not hops:
                errors.append(
                    Error(
                        f"'list_select_related' refers to {path!r}, which is not a "
                        f"field path on {panel.opts.label}.",
                        obj=type(panel),
                        id="vantage.E018",
                    )
                )
            elif any(hop.is_multivalued for hop in hops):
                errors.append(
                    Error(
                        f"'list_select_related' refers to {path!r}, which crosses a "
                        f"multi-valued relation.",
                        hint="select_related cannot follow a reverse FK or M2M; those "
                        "are prefetched, and the optimiser already does it.",
                        obj=type(panel),
                        id="vantage.E018",
                    )
                )
        return errors

    def _check_related_tabs(self, panel: ModelPanel) -> list[Error]:
        """``related_tabs`` is tri-state: None decides by count, True/False assert."""
        value = panel.related_tabs
        if value is None or isinstance(value, bool):
            return []
        return [
            Error(
                f"'related_tabs' must be True, False or None; got {value!r}.",
                hint="None lets the panel decide from how many relations there are.",
                obj=type(panel),
                id="vantage.E019",
            )
        ]

    def _check_data_quality(self, panel: ModelPanel) -> list[Error]:
        """``data_quality`` is False, None, or a list of real check names."""
        value = panel.data_quality
        if value is None or isinstance(value, bool):
            return [] if value is not True else self._dq_error(panel, value)
        if not isinstance(value, list | tuple):
            return self._dq_error(panel, value)
        from vantage.dataquality import get_checks

        known = {c.name for c in get_checks()}
        unknown = [n for n in value if n not in known]
        if not unknown:
            return []
        return [
            Error(
                f"'data_quality' names unknown check(s) {unknown!r} on {panel.opts.label}.",
                hint=f"Known checks: {', '.join(sorted(known))}.",
                obj=type(panel),
                id="vantage.E063",
            )
        ]

    def _dq_error(self, panel: ModelPanel, value) -> list[Error]:
        return [
            Error(
                f"'data_quality' must be False, None or a list of check names; got {value!r}.",
                hint="False leaves the model out of the audit; a list skips those checks.",
                obj=type(panel),
                id="vantage.E063",
            )
        ]

    def _check_undo(self, panel: ModelPanel) -> list[Error]:
        """``undo`` is tri-state like ``related_tabs``; anything else is a typo."""
        value = getattr(panel, "undo", None)
        if value is None or isinstance(value, bool):
            return []
        return [
            Error(
                f"'undo' must be True, False or None; got {value!r}.",
                hint="None follows VANTAGE['UNDO_WINDOW']; False turns undo off for this model.",
                obj=type(panel),
                id="vantage.E077",
            )
        ]

    def _check_history(self, panel: ModelPanel) -> list[Error]:
        """``history`` is ``None``, ``True``, ``False`` or ``"view"``.

        ``True`` while the audit log is off is a contradiction rather than a typo: the
        page replays the log, and with no log there is nothing to replay. Said at
        ``check`` time instead of a page that silently 404s.
        """
        from vantage.conf import vantage_settings

        value = getattr(panel, "history", None)
        if not (value is None or isinstance(value, bool) or value == "view"):
            return [
                Error(
                    f"'history' must be True, False, \"view\" or None; got {value!r}.",
                    hint=(
                        'None follows VANTAGE["AUDIT_LOG"]; "view" shows history without '
                        "restore; False removes the page."
                    ),
                    obj=type(panel),
                    id="vantage.E091",
                )
            ]
        if value is True and not vantage_settings.AUDIT_LOG:
            return [
                Error(
                    f"{type(panel).__name__} sets history = True, but VANTAGE['AUDIT_LOG'] "
                    "is off, so there is no history to show.",
                    hint="Turn the audit log on, or leave 'history' unset.",
                    obj=type(panel),
                    id="vantage.E092",
                )
            ]
        return []

    def _check_removed(self, panel: ModelPanel) -> list[Error]:
        """Fail loudly on an attribute that no longer exists.

        Silently ignoring a withdrawn attribute is the same bug the withdrawal was
        meant to fix: the author sets it, nothing happens, and nothing says so.
        """
        errors = []
        for name, replacement in REMOVED_ATTRIBUTES.items():
            if getattr(panel, name, None) is not None:
                errors.append(
                    Error(
                        f"{name!r} is no longer a Vantage panel attribute.",
                        hint=replacement,
                        obj=type(panel),
                        id="vantage.E020",
                    )
                )
        return errors

    def _check_read_only(self, panel: ModelPanel) -> list[Error]:
        """``read_only`` is a bool or ``None``; ``editable_fields`` names real fields."""
        errors: list[Error] = []
        value = getattr(panel, "read_only", None)
        if not (value is None or isinstance(value, bool)):
            errors.append(
                Error(
                    f"'read_only' must be True, False or None; got {value!r}.",
                    hint='None follows VANTAGE["UNMANAGED_READ_ONLY"] for unmanaged models.',
                    obj=type(panel),
                    id="vantage.E122",
                )
            )
        editable = getattr(panel, "editable_fields", None)
        if editable is None:
            return errors
        if not isinstance(editable, list | tuple):
            return [
                *errors,
                Error(
                    f"'editable_fields' must be a list of field names; got {editable!r}.",
                    obj=type(panel),
                    id="vantage.E123",
                ),
            ]
        from vantage.fieldperms import rule_fields

        names = {field.name for field in rule_fields(panel.model)}
        for name in editable:
            if name not in names:
                errors.append(
                    Error(
                        f"'editable_fields' names {name!r}, which is not an editable field "
                        f"of {panel.model._meta.label}.",
                        obj=type(panel),
                        id="vantage.E123",
                    )
                )
        return errors

    def _check_agent_attributes(self, panel: ModelPanel) -> list[Error]:
        """``agent_access`` is a known level or ``None``; ``agent_hidden_fields`` names fields."""
        errors: list[Error] = []
        access = getattr(panel, "agent_access", None)
        if access is not None and access not in ("none", "read", "write"):
            errors.append(
                Error(
                    f"'agent_access' must be 'none', 'read', 'write' or None; got {access!r}.",
                    hint='None follows VANTAGE["AGENT_DEFAULT_ACCESS"].',
                    obj=type(panel),
                    id="vantage.E124",
                )
            )
        hidden = getattr(panel, "agent_hidden_fields", None)
        if hidden is None:
            return errors
        if not isinstance(hidden, list | tuple) or any(not isinstance(n, str) for n in hidden):
            return [
                *errors,
                Error(
                    f"'agent_hidden_fields' must be a list of field names; got {hidden!r}.",
                    obj=type(panel),
                    id="vantage.E125",
                ),
            ]
        names = {f.name for f in panel.model._meta.get_fields()}
        for name in hidden:
            if name not in names:
                errors.append(
                    Error(
                        f"'agent_hidden_fields' names {name!r}, which is not a field of "
                        f"{panel.model._meta.label}.",
                        obj=type(panel),
                        id="vantage.E125",
                    )
                )
        return errors

    def _check_widget_overrides(self, panel: ModelPanel) -> list[Error]:
        """``formfield_overrides`` keys are field classes; ``widgets`` keys are fields.

        Checked here because both are read only when a form is built, so a typo would
        otherwise surface as a control that quietly stayed inferred (E120, E121).
        """
        from django import forms as django_forms

        errors: list[Error] = []
        overrides = getattr(panel, "formfield_overrides", None)
        if overrides is not None:
            valid = isinstance(overrides, dict) and all(
                isinstance(key, type) and issubclass(key, models.Field) and isinstance(value, dict)
                for key, value in overrides.items()
            )
            if not valid:
                errors.append(
                    Error(
                        "'formfield_overrides' must map model field classes to dicts of "
                        f"form field arguments; got {overrides!r}.",
                        hint='For example {models.TextField: {"widget": forms.Textarea}}.',
                        obj=type(panel),
                        id="vantage.E120",
                    )
                )
        widgets = getattr(panel, "widgets", None)
        if widgets is not None:
            if not isinstance(widgets, dict):
                errors.append(
                    Error(
                        f"'widgets' must be a dict of field name to widget; got {widgets!r}.",
                        obj=type(panel),
                        id="vantage.E121",
                    )
                )
                return errors
            names = {f.name for f in panel.model._meta.get_fields()}
            for name, widget in widgets.items():
                is_widget = isinstance(widget, django_forms.Widget) or (
                    isinstance(widget, type) and issubclass(widget, django_forms.Widget)
                )
                if name not in names or not is_widget:
                    problem = (
                        f"{name!r} is not a field on {panel.model._meta.label}"
                        if name not in names
                        else f"{widget!r} is not a form widget"
                    )
                    errors.append(
                        Error(
                            f"'widgets' entry {name!r}: {problem}.",
                            hint="Keys are model field names; values are Widget classes "
                            "or instances.",
                            obj=type(panel),
                            id="vantage.E121",
                        )
                    )
        return errors

    # ── list views ──────────────────────────────────────────────────────────

    def _check_list_views(self, panel: ModelPanel) -> list[Error]:
        """``list_views`` and the fields each view is arranged by (E070 to E076).

        Run against what is *declared*, field by field, so a typo in ``kanban_field``
        is reported even when ``list_views`` is left to inference — where the panel
        would otherwise just quietly lose its board.
        """
        from django.db import models

        from vantage.listviews import MODES
        from vantage.listviews.inference import KANBAN_MAX_COLUMNS, is_point_field, kanban_field_ok
        from vantage.listviews.kanban import local_field

        errors: list[Error] = []

        def error(message: str, ident: str, hint: str | None = None) -> None:
            errors.append(Error(message, hint=hint, obj=type(panel), id=ident))

        if panel.kanban_field is not None:
            field = local_field(panel.model, panel.kanban_field)
            if field is None or not kanban_field_ok(field):
                error(
                    f"'kanban_field' is {panel.kanban_field!r}, which is not a field on "
                    f"{panel.opts.label} with between 2 and {KANBAN_MAX_COLUMNS} choices, "
                    "or a BooleanField.",
                    "vantage.E072",
                    "A board needs one column per value, so the values have to be few and known.",
                )
        if panel.calendar_field is not None:
            field = local_field(panel.model, panel.calendar_field)
            if not isinstance(field, models.DateField):
                error(
                    f"'calendar_field' is {panel.calendar_field!r}, which is not a DateField "
                    f"or DateTimeField on {panel.opts.label}.",
                    "vantage.E073",
                )
        if panel.gallery_field is not None:
            field = local_field(panel.model, panel.gallery_field)
            if not isinstance(field, models.FileField):
                error(
                    f"'gallery_field' is {panel.gallery_field!r}, which is not an ImageField "
                    f"or FileField on {panel.opts.label}.",
                    "vantage.E074",
                )
        if panel.map_fields is not None:
            value = panel.map_fields
            numbers = (models.FloatField, models.DecimalField)
            if isinstance(value, str):
                field = local_field(panel.model, value)
                ok = field is not None and is_point_field(field)
            else:
                pair = list(value) if isinstance(value, list | tuple) else []
                ok = len(pair) == 2 and all(
                    isinstance(local_field(panel.model, name), numbers) for name in pair
                )
            if not ok:
                error(
                    f"'map_fields' is {value!r}, which is neither a PointField nor a "
                    f"(latitude, longitude) pair of Float/Decimal fields on {panel.opts.label}.",
                    "vantage.E075",
                    'Write map_fields = ("latitude", "longitude") or name a PointField.',
                )
        for entry in panel.card_fields or ():
            if not self._resolves(panel, entry):
                errors.append(self._error(panel, "card_fields", entry, "vantage.E076"))

        # The pickers' choices: each must be something the view could be arranged by,
        # or the picker would offer a field that silently falls back to the default.
        pickers = (
            (
                "kanban_fields",
                "vantage.E078",
                kanban_field_ok,
                "a field with 2 to 12 choices, or a BooleanField",
            ),
            (
                "calendar_fields",
                "vantage.E079",
                lambda f: isinstance(f, models.DateField),
                "a DateField or DateTimeField",
            ),
        )
        for attr, ident, ok, wanted in pickers:
            declared = getattr(panel, attr)
            if declared is None:
                continue
            if isinstance(declared, str) or not isinstance(declared, list | tuple):
                error(f"'{attr}' must be a list of field names; got {declared!r}.", ident)
                continue
            for name in declared:
                field = local_field(panel.model, name)
                if field is None or not ok(field):
                    error(
                        f"'{attr}' includes {name!r}, which is not {wanted} on {panel.opts.label}.",
                        ident,
                    )

        if panel.list_views is None:
            return errors
        if isinstance(panel.list_views, str) or not panel.list_views:
            error(
                '\'list_views\' must be a non-empty list, such as ["table", "kanban"].',
                "vantage.E070",
            )
            return errors
        for name in panel.list_views:
            mode = MODES.get(name)
            if mode is None:
                error(
                    f"'list_views' refers to {name!r}, which is not a list view.",
                    "vantage.E070",
                    f"Choose from: {', '.join(MODES)}.",
                )
            elif not mode.supports(panel):
                error(
                    f"'list_views' includes {name!r}, but {panel.opts.label} has no field "
                    "that view can be arranged by.",
                    "vantage.E071",
                    f"Set '{_FIELD_ATTR.get(name, name)}' on the panel, or remove {name!r}.",
                )
        return errors

    # ── sensitive values ────────────────────────────────────────────────────

    def _check_sensitive_fields(self, panel: ModelPanel) -> list[Error]:
        """``sensitive_fields`` must be a list of names the model actually has.

        A typo here is the worst kind of silent: the field the author meant to mask is
        printed in full, and nothing on the page says the declaration did nothing.
        """
        declared = panel.sensitive_fields
        if declared is None:
            return []
        if isinstance(declared, str) or not isinstance(declared, list | tuple | set | frozenset):
            return [
                Error(
                    f"'sensitive_fields' must be a list of field names; got {declared!r}.",
                    hint="Use [] to switch masking off for this model.",
                    obj=type(panel),
                    id="vantage.E090",
                )
            ]
        return [
            Error(
                f"'sensitive_fields' refers to {name!r}, which is not a field or "
                f"attribute of {panel.opts.label}.",
                hint="An unknown name masks nothing, so the field you meant is shown.",
                obj=type(panel),
                id="vantage.E090",
            )
            for name in declared
            if not (resolve_path(panel.model, str(name)) or hasattr(panel.model, str(name)))
        ]

    def _check_sensitive_lookups(self, panel: ModelPanel) -> list[Warning]:
        """A sensitive field the panel *explicitly* asked to search, filter or sort by.

        Vantage drops it at request time either way — a search box over a secret is a
        guessing oracle, a filter's row count is one, and so is a sort order — so this
        is a warning that the declaration does nothing, not a vulnerability report.
        Inferred configuration never includes one, which is why only declared
        attributes are checked.
        """
        from vantage.sensitive import is_sensitive_path

        declared = {
            "list_search": panel.list_search,
            "list_filter": panel.list_filter,
            "ordering": panel.ordering,
        }
        if panel.search_fields is not None and panel.search_fields is panel.list_search:
            declared["search_fields"] = declared.pop("list_search")

        warnings: list[Warning] = []
        for attr, entries in declared.items():
            for entry in entries or ():
                path = str(entry).lstrip("-^=@")
                if path == "?" or not resolve_path(panel.model, path):
                    continue
                if is_sensitive_path(panel, path):
                    warnings.append(
                        Warning(
                            f"{attr!r} lists {entry!r}, which is a sensitive field on "
                            f"{panel.opts.label}; it is ignored there.",
                            hint="Searching, filtering or sorting by a masked value would "
                            "reveal it a guess at a time. Remove it, or take it out of "
                            "masking with sensitive_fields if it is not actually secret.",
                            obj=type(panel),
                            id="vantage.W090",
                        )
                    )
        return warnings

    # ── approval workflows ──────────────────────────────────────────────────

    def _check_requires_approval(self, panel: ModelPanel) -> list[Error]:
        """``requires_approval`` must name fields a change can actually be held back for.

        Every failure here is silent at runtime by design — the entry is skipped, so the
        edit page keeps working — which is exactly why it has to be loud at ``check``
        time: a typo would mean a field the author meant to protect saves directly.
        """
        from django.db import models

        from vantage.formviews import form_editable_names

        declared = getattr(panel, "requires_approval", None)
        if declared is None:
            return []
        if isinstance(declared, str) or not isinstance(declared, list | tuple):
            return [
                Error(
                    f"'requires_approval' must be a list of field names; got {declared!r}.",
                    hint='For example: requires_approval = ["price", "status"].',
                    obj=type(panel),
                    id="vantage.E105",
                )
            ]
        editable = set(form_editable_names(panel))
        errors: list[Error] = []
        for name in declared:
            try:
                field = panel.model._meta.get_field(str(name))
            except Exception:
                errors.append(
                    Error(
                        f"'requires_approval' refers to {name!r}, which is not a field of "
                        f"{panel.opts.label}.",
                        hint="An unknown name protects nothing: the field you meant saves "
                        "without approval.",
                        obj=type(panel),
                        id="vantage.E106",
                    )
                )
                continue
            if field.many_to_many or not getattr(field, "concrete", False):
                errors.append(
                    Error(
                        f"'requires_approval' refers to {name!r}, which is a many-to-many "
                        "or reverse relation. Those are written after the record, so a "
                        "change to one cannot be held back for approval.",
                        obj=type(panel),
                        id="vantage.E108",
                    )
                )
            elif isinstance(field, models.FileField):
                errors.append(
                    Error(
                        f"'requires_approval' refers to {name!r}, which is a file field. "
                        "An upload is stored as it is saved, so it cannot wait for approval.",
                        obj=type(panel),
                        id="vantage.E108",
                    )
                )
            elif name not in editable:
                errors.append(
                    Error(
                        f"'requires_approval' refers to {name!r}, which this panel's form "
                        "does not let anyone edit.",
                        hint="It is not editable, or it is in readonly_fields or exclude, "
                        "or the panel's fields leave it out. Nothing can change it here, so "
                        "there is nothing to approve.",
                        obj=type(panel),
                        id="vantage.E107",
                    )
                )
        return errors

    def _check_field_permissions(self, panel: ModelPanel) -> list[Error]:
        """``field_permissions``: role name to ``{field: level}`` (E110 to E114).

        At request time a malformed entry is skipped rather than raised on, so one typo
        cannot take every page down — which means a rule that names a misspelt field
        restricts nothing, and the field it meant to protect is shown. Hence errors.
        Whether the role exists is the database's business and is not checked here.
        """
        from vantage.fieldperms import normalise_level, rule_fields

        declared = getattr(panel, "field_permissions", None)
        if declared is None:
            return []
        if not isinstance(declared, dict):
            return [
                Error(
                    f"'field_permissions' must be a dict of role name to rules; got {declared!r}.",
                    hint='For example {"Support": {"price": "readonly"}}.',
                    obj=type(panel),
                    id="vantage.E110",
                )
            ]
        errors: list[Error] = []
        names = {f.name for f in rule_fields(panel.model)}
        pk = panel.opts.pk.name
        for role, rules in declared.items():
            if not isinstance(role, str) or not isinstance(rules, dict):
                errors.append(
                    Error(
                        f"'field_permissions' entry {role!r} must map a role name to a dict "
                        f"of field name to level; got {rules!r}.",
                        obj=type(panel),
                        id="vantage.E111",
                    )
                )
                continue
            for name, level in rules.items():
                if name == pk:
                    errors.append(
                        Error(
                            f"'field_permissions' for {role!r} restricts the primary key "
                            f"{name!r} of {panel.opts.label}.",
                            hint="Every link and row is built from it, so it cannot be hidden "
                            "or made read-only. Restrict the record with permissions instead.",
                            obj=type(panel),
                            id="vantage.E114",
                        )
                    )
                elif name not in names:
                    errors.append(
                        Error(
                            f"'field_permissions' for {role!r} refers to {name!r}, which is "
                            f"not a field of {panel.opts.label}.",
                            hint="An unknown name restricts nothing, so the field you meant "
                            "is shown and writable.",
                            obj=type(panel),
                            id="vantage.E112",
                        )
                    )
                if normalise_level(level) is None:
                    errors.append(
                        Error(
                            f"'field_permissions' for {role!r} sets {name!r} to {level!r}, "
                            "which is not a level.",
                            hint='Use "hidden" or "readonly" (or "read-only").',
                            obj=type(panel),
                            id="vantage.E113",
                        )
                    )
        return errors


#: The attribute that tells each view which field to use, for E071's hint.
_FIELD_ATTR = {
    "kanban": "kanban_field",
    "calendar": "calendar_field",
    "gallery": "gallery_field",
    "map": "map_fields",
}
