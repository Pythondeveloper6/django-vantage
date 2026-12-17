"""The search endpoint behind relation pickers.

A ``<select>`` over fifty thousand rows is not a control, it is an outage: the browser
renders every option into the DOM and the page stops responding. Above a threshold
the widget layer already flags a relation as ``needs_search``; this is what it talks
to.

The whole surface is one endpoint returning one shape, deliberately. A per-model
endpoint would multiply the places that have to get the permission check right, and
the permission check is the entire risk here — an autocomplete is a read API over
arbitrary models, and the naive version happily enumerates a table the caller cannot
open.
"""

from __future__ import annotations

from django.apps import apps as django_apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _

from vantage.sensitive import safe_str

__all__ = ["AutocompleteView", "build_urls", "options_response"]

#: Options per response. Enough to scroll, few enough that the payload stays small
#: and the user is nudged towards typing rather than browsing.
PAGE_SIZE = 20


class AutocompleteView:
    """Options for a relation field, scoped to what the caller may see."""

    site = None

    @classmethod
    def as_view(cls, site=None):
        def view(request, *args, **kwargs):
            return cls(site).handle(request)

        return view

    def __init__(self, site) -> None:
        self.site = site

    def handle(self, request):
        from vantage.permissions import get_permissions

        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.is_staff:
            raise PermissionDenied(_("Sign in required."))

        model = self._resolve_model(request.GET.get("model", ""))
        panel = self._resolve_panel(model)

        permissions = get_permissions()
        # The whole point of the endpoint's single-entry design: one place where the
        # permission is checked, and it is checked against the *target* model rather
        # than the page the request came from.
        if not permissions.has_model_perm(request, model, "view"):
            raise PermissionDenied(_("You cannot view those records."))

        queryset = permissions.filter_queryset(request, panel.get_queryset(request), "view")

        depends_field = request.GET.get("depends_field", "").strip()
        if depends_field:
            depends_value = request.GET.get("depends_value", "")
            queryset = self._apply_depends_filter(
                queryset, model, panel, request, depends_field, depends_value
            )

        term = request.GET.get("q", "").strip()
        if term:
            queryset = queryset.filter(self._search_q(panel, term, request))
        from vantage.fieldperms import safe_label

        # A label that prints a field hidden from this person falls back to
        # "<Model> #<pk>", the same rule safe_str applies to a secret.
        return options_response(
            queryset, term, label=lambda obj: safe_label(request, obj, self.site)
        )

    # ── resolution ──────────────────────────────────────────────────────────

    def _resolve_model(self, label: str):
        """``"shop.Product"`` to the model, refusing anything not registered.

        Going through the registry rather than ``get_model`` alone is the guard that
        matters: it means the endpoint can only ever reach models this panel already
        exposes, so an attacker cannot name ``auth.Permission`` or a model from an
        unrelated app and enumerate it.
        """
        try:
            model = django_apps.get_model(label)
        except (LookupError, ValueError):
            raise PermissionDenied(_("Unknown model.")) from None
        if model is None or not self.site.is_registered(model):
            raise PermissionDenied(_("Unknown model."))
        return model

    def _resolve_panel(self, model):
        return self.site.get_panel(model)

    @staticmethod
    def _apply_depends_filter(
        queryset, model, panel, request, depends_field: str, depends_value: str
    ):
        """Filter ``queryset`` by a parent picker's value, refusing untrusted lookups.

        Only concrete fields on ``model._meta`` (by ``name`` or ``attname`` such as
        ``country_id``) are accepted; relation traversals (``__``), sensitive fields
        and fields hidden from this caller are rejected with an empty queryset.
        """
        if "__" in depends_field:
            return queryset.none()

        target_field = None
        for field in model._meta.concrete_fields:
            if depends_field == field.name or depends_field == field.attname:
                target_field = field
                break
        if target_field is None:
            return queryset.none()

        from vantage.fieldperms import is_hidden_path
        from vantage.sensitive import is_sensitive_path

        if is_sensitive_path(panel, target_field.name) or is_hidden_path(
            request, panel, target_field.name
        ):
            return queryset.none()

        coercer = (
            target_field.target_field
            if getattr(target_field, "is_relation", False) and hasattr(target_field, "target_field")
            else target_field
        )
        try:
            coerced = coercer.to_python(depends_value)
        except (ValidationError, ValueError, TypeError):
            return queryset.none()

        if coerced is None or coerced == "":
            return queryset.none()

        try:
            return queryset.filter(**{target_field.attname: coerced})
        except (ValidationError, ValueError, TypeError):
            return queryset.none()

    @staticmethod
    def _search_q(panel, term: str, request=None) -> Q:
        combined = Q()
        # With the request: a field hidden from this person is not searchable here
        # either, or typing into a picker would be a way to probe it.
        paths = panel.get_list_search(request) or []
        for path in paths:
            combined |= Q(**{f"{path.lstrip('^=@')}__icontains": term})
        if not paths:
            # Nothing declared or inferred as searchable: fall back to the label
            # column so the picker is still usable rather than silently inert.
            from vantage.fieldperms import is_hidden_path
            from vantage.inference import infer_list_link
            from vantage.sensitive import is_sensitive_path

            link = infer_list_link(panel.model)
            if is_sensitive_path(panel, link) or is_hidden_path(request, panel, link):
                # Matching on a secret, even to fill a picker, answers "does any row's
                # token contain sk_live_4f?" one keystroke at a time.
                return Q(pk__in=[])
            combined = Q(**{f"{link}__icontains": term})
        return combined


def options_response(queryset, term: str, *, label=safe_str) -> JsonResponse:
    """One page of picker options in the shape ``combobox.js`` reads.

    Shared with any other endpoint that feeds the same widget — the roles screen's
    member picker is one — so the shape cannot drift between them.
    """
    # One extra row answers "is there more" without a COUNT over a table that may be
    # enormous, which is the thing this endpoint exists to avoid touching.
    rows = list(queryset[: PAGE_SIZE + 1])
    more = len(rows) > PAGE_SIZE
    return JsonResponse(
        {
            "results": [{"id": str(obj.pk), "text": label(obj)} for obj in rows[:PAGE_SIZE]],
            "more": more,
            "term": term,
        },
        headers={"Cache-Control": "no-store"},
    )


def build_urls(site) -> list:
    from django.urls import path

    return [
        path("_/autocomplete/", AutocompleteView.as_view(site=site), name="autocomplete"),
    ]
