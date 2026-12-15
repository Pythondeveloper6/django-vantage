"""A read/write JSON API over every registered panel.

The promise is the one in the module docstring of :mod:`vantage.serialize`: the HTML
page and the JSON endpoint describe the same record by calling the same functions,
rather than by two implementations agreeing to. Nothing here re-decides who may see or
change a row, which columns a list page shows, how a page is filtered or sorted, or how
a value is rendered — those questions already have one answer each, in
:mod:`vantage.permissions`, :mod:`vantage.listquery`, :mod:`vantage.filters`,
:mod:`vantage.pagination` and :mod:`vantage.serialize`, and this module is a thin HTTP
skin over all five. A second implementation of any of them would be a second set of
bugs, and for permissions specifically it would be a security hole.

**Reachable models.** A route only exists for a model :func:`vantage.sites.site.register`
has actually registered — see :func:`build_urls`. The one endpoint that still takes a
model name as *input* rather than as part of the URL, :class:`SchemaView`, resolves it
the same way :class:`vantage.autocomplete.AutocompleteView` does: through the registry,
never through ``django.apps.apps.get_model`` alone. That is what stops a client naming
``auth.Permission`` or a model from an unrelated app.

**Authentication.** Session, exactly like the panel itself — the same cookie, the same
``request.user``, no separate login. A script authenticates by POSTing credentials to
the panel's own login view and keeping the session cookie, precisely as a browser does;
see ``docs/api.md`` for the two-line recipe. CSRF is never exempted: every unsafe verb
is protected the same way an HTML form post is, by ``CsrfViewMiddleware``, and a script
carries the token in ``X-CSRFToken`` because a JSON body has no hidden input to hide it
in.

**Errors are data.** Every refusal in this module is a caught exception turned into a
:class:`django.http.JsonResponse` — never an uncaught one left for Django's own
exception middleware, which would hand a JSON client an HTML page it cannot parse. The
shapes and status codes are documented in ``docs/api.md``; the short version is
``401`` unauthenticated, ``403`` forbidden, ``404`` not found, ``422`` your data does
not validate, ``409`` somebody already changed the row (or it cannot be deleted without
taking other rows with it).

**Pagination is cursor-only.** ``LIMIT 20 OFFSET 100000`` makes the database produce
and discard a hundred thousand rows to hand back twenty; :mod:`vantage.pagination`
built :class:`~vantage.pagination.KeysetPaginator` for exactly this reason, and it had
no caller until this module. There is no page-number mode here to fall back to — a
sort this endpoint cannot express as a keyset window is refused with ``400`` rather
than silently paged by offset, which would reintroduce the cost this whole design
exists to avoid.

**Query cost does not grow with row count.** The list endpoint derives
``select_related``/``prefetch_related`` from the columns actually requested — the
panel's own inferred list joins, plus :func:`vantage.optimizer.plan_related` over
whatever ``?fields=`` asked for beyond them — so asking for more columns costs more
joins and nothing else scales with the size of the table.
"""

from __future__ import annotations

import json
from typing import Any

from django import forms
from django.apps import apps as django_apps
from django.core.exceptions import PermissionDenied
from django.db import router, transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.urls import NoReverseMatch, path, reverse
from django.views import View

from vantage import concurrency, dryrun, fieldperms, formviews, listquery, security
from vantage.inline import form_errors, json_to_form_data
from vantage.optimizer import plan_related
from vantage.pagination import (
    InvalidCursor,
    KeysetPaginator,
    KeysetUnsupported,
    with_total_ordering,
)
from vantage.permissions import get_permissions
from vantage.serialize import (
    field_schema,
    filter_payload,
    json_value,
    object_fields,
    record_fields,
    row,
)
from vantage.widgets import build_form_class

__all__ = [
    "ApiError",
    "ListCreateView",
    "RecordDetailView",
    "SchemaView",
    "build_urls",
    "csrf_failure",
    "model_schema",
]

#: The model-level permission each HTTP verb answers to. Matches the four actions
#: ``vantage.permissions.ACTIONS`` defines; there is no fifth for "list" versus
#: "retrieve" because the queryset-level scoping — not the model-level gate — is what
#: tells those two apart, exactly as it does for the HTML list and detail pages.
ACTION_FOR_METHOD: dict[str, str] = {
    "GET": "view",
    "HEAD": "view",
    "POST": "add",
    "PUT": "change",
    "PATCH": "change",
    "DELETE": "delete",
}

#: Bounds on ``?page_size=``. The floor keeps a client from turning a table into a
#: million single-row requests; the ceiling is the same reasoning the autocomplete
#: endpoint's ``PAGE_SIZE`` cap uses — a page is for paging, not for a client that
#: would rather not.
MIN_PAGE_SIZE = 1
MAX_PAGE_SIZE = 200


# ── errors as data ──────────────────────────────────────────────────────────


def json_response(payload: Any, *, status: int = 200) -> JsonResponse:
    """Every success response goes through here, for the one header they all need.

    ``no-store`` because every payload is permission-scoped to the caller — the same
    reasoning :class:`vantage.autocomplete.AutocompleteView` and
    :class:`vantage.search.SearchJSONView` already apply to their own responses. A
    shared cache handing one user's rows to the next would undo every check above it.
    """
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    return response


def error_response(status: int, detail: str, **extra: Any) -> JsonResponse:
    """``{"detail": "..."}``, plus whatever the caller needs to say more precisely.

    The one shape every error in this module takes. ``detail`` is always a sentence a
    person could read; ``extra`` carries the structured part — ``errors`` for a
    validation failure, ``conflict`` for a stale write — documented field by field in
    ``docs/api.md``.
    """
    return json_response({"detail": detail, **extra}, status=status)


class ApiError(Exception):
    """A refusal with a status code attached, caught by :class:`ApiView.dispatch`.

    Raised from anywhere below a view's ``dispatch`` — resolving the model, checking a
    permission, parsing the body — so that every one of those call sites reports itself
    the same way rather than each inventing its own ``JsonResponse``.
    """

    def __init__(self, status: int, detail: str, **extra: Any) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.extra = extra

    def response(self) -> JsonResponse:
        return error_response(self.status, self.detail, **self.extra)


class RateLimited(ApiError):
    """429 with ``Retry-After``."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(429, "Too many requests. Slow down.")
        self.retry_after = max(1, int(retry_after))

    def response(self) -> JsonResponse:
        response = super().response()
        response["Retry-After"] = str(self.retry_after)
        return response


class _EarlyResponse(Exception):
    """Carries a ready-made response out of ``authenticate`` (a CSRF rejection)."""

    def __init__(self, response) -> None:
        super().__init__("early response")
        self.response = response


class BadRequest(ApiError):
    """A malformed request body. Always a 400 — this is about shape, not content."""

    def __init__(self, detail: str) -> None:
        super().__init__(400, detail)


def csrf_failure(request, reason: str = "") -> JsonResponse:
    """A JSON-shaped CSRF rejection, for a project that points ``CSRF_FAILURE_VIEW`` here.

    ``CsrfViewMiddleware`` rejects a forged or missing token from ``process_view``,
    entirely before any view — this one included — is called, so there is no
    ``dispatch()`` here to catch it. Django's own ``django.views.csrf.csrf_failure``
    renders an HTML page there instead, which is exactly the thing this module's
    docstring says a JSON client cannot read. Point the *whole project's*
    ``CSRF_FAILURE_VIEW`` at this to make that one failure JSON too; see
    ``docs/api.md`` for the trade-off of doing that project-wide.
    """
    if reason:
        detail = f"CSRF verification failed: {reason}"
    else:
        detail = (
            "CSRF verification failed. Send the token from the 'csrftoken' cookie "
            "back in an 'X-CSRFToken' header."
        )
    return error_response(403, detail)


def _with_field_defaults(
    form_class, editable: list[str], submitted: dict[str, Any]
) -> dict[str, Any]:
    """Fill in a create payload's gaps with each field's own model default.

    An HTML create page can never actually omit a required field with a default: the
    widget renders pre-filled with it — ``Field.formfield()`` sets exactly that as the
    form field's ``initial`` — and an untouched control still submits that value. A
    JSON client that reasonably leaves out a field it does not care about would
    otherwise see "This field is required" for a field the HTML form never asks about.
    Only fills what the client left out; anything submitted, including an explicit
    ``null``, is never overridden by this.
    """
    filled = dict(submitted)
    for name in editable:
        if name in filled:
            continue
        field = form_class.base_fields.get(name)
        if field is None:
            continue
        initial = field.initial() if callable(field.initial) else field.initial
        if initial is not None:
            filled[name] = json_value(initial)
    return filled


def _parse_json_body(request) -> dict[str, Any]:
    """The request body as a JSON object, or a :class:`BadRequest`."""
    if not request.body:
        return {}
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadRequest("The request body was not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise BadRequest("The request body must be a JSON object.")
    return payload


class WriteBody:
    """A create/update body, from JSON or from ``multipart/form-data``.

    A JSON body is ``{"fields": {...}, "version": "...", "note": "..."}``. A multipart
    body carries the *same* three keys as form parts — ``fields`` as a JSON-encoded
    string, ``version`` and ``note`` as plain text — and each uploaded file as a part
    named after the field it belongs to. Keeping the JSON object in a part rather than
    inventing a second flat encoding means a boolean, a ``null`` or a JSON column is
    decoded by the one conversion (:func:`vantage.inline.json_to_form_data`) whichever
    way it arrived.
    """

    def __init__(self, request) -> None:
        self.files = None
        content_type = (request.content_type or "").lower()
        if content_type == "multipart/form-data":
            data, self.files = self._parse_multipart(request)
            raw = data.get("fields", "{}")
            try:
                fields = json.loads(raw) if raw else {}
            except ValueError as exc:
                raise BadRequest("The 'fields' part was not valid JSON.") from exc
            if not isinstance(fields, dict):
                raise BadRequest("The 'fields' part must be a JSON object.")
            self.fields: Any = fields
            self.version = data.get("version")
            self.note = data.get("note")
            # An upload for a field is its value; so is naming the part at all.
            self.has_fields = True
            return
        payload = _parse_json_body(request)
        self.fields = payload.get("fields")
        self.version = payload.get("version")
        self.note = payload.get("note")
        self.has_fields = isinstance(self.fields, dict)

    @staticmethod
    def _parse_multipart(request):
        """POST is parsed by Django; PUT and PATCH are not, so parse them ourselves."""
        try:
            if request.method == "POST":
                return request.POST, request.FILES
            data, files = request.parse_file_upload(request.META, request)
        except Exception as exc:  # MultiPartParserError, TooManyFilesSent, ...
            raise BadRequest(f"The multipart body could not be read: {exc}") from exc
        # PanelSecurityMiddleware screens request.FILES; a PUT/PATCH body is parsed here,
        # after it, so screen it the same way.
        for key in files:
            for upload in files.getlist(key):
                problems = security.inspect_upload(upload)
                if problems:
                    raise BadRequest("; ".join(problems))
        return data, files

    def require_fields(self) -> dict[str, Any]:
        if not self.has_fields:
            raise BadRequest("The request body must include a 'fields' object.")
        return self.fields

    @property
    def uploaded_names(self) -> list[str]:
        return list(self.files) if self.files is not None else []


def _bind(form_class, values: dict[str, Any], body: WriteBody, **kwargs):
    """The bound form for a write, with uploads and file clears applied.

    A file field is cleared by sending ``null`` for it, which here becomes the clear
    checkbox the HTML control posts — the one rule for "remove the stored file" that
    ``ClearableFileInput`` already implements, including its refusal to clear a
    required field.
    """
    data = json_to_form_data(form_class, values)
    for name, value in values.items():
        field = form_class.base_fields.get(name)
        if value is None and field is not None and isinstance(field.widget, forms.FileInput):
            data[f"{name}-clear"] = "on"
    return form_class(data=data, files=body.files, **kwargs)


def refuse_agent_hidden(request, panel, names) -> None:
    """422 when an agent's write names a field the panel hides from agents.

    No-op for a person. The error has the shape of any validation failure, keyed by field
    name, and the check runs before the dry-run branch so a preview refuses identically.
    """
    from vantage import agents
    from vantage.agentdata import AgentFieldError, reject_hidden_writes

    if agents.current_agent(request) is None:
        return
    try:
        reject_hidden_writes(panel, names)
    except AgentFieldError as exc:
        raise ApiError(
            422,
            "Validation failed.",
            errors={name: ["This field is not available to agents."] for name in exc.names},
        ) from exc


# ── the registry guard ──────────────────────────────────────────────────────


def _resolve_model(site, app_label: str, model_name: str):
    """``("shop", "Product")`` to the model, refusing anything not registered.

    Restated from :meth:`vantage.autocomplete.AutocompleteView._resolve_model` rather
    than imported, because the two answer slightly different questions: that endpoint
    takes a model as a *query parameter* on one shared URL and so must guard against a
    client naming any model at all, on every call. Every route this module builds
    already names its model in the *path*, at mount time, from ``site.panels()`` — see
    :func:`build_urls` — so ``SchemaView`` aside, the guard below is never the only
    thing standing between a request and an unregistered model; it is defence in depth
    for the one endpoint that still resolves a model from caller input.

    404 rather than the autocomplete endpoint's 403: a bad model name here is a URL
    that does not name a resource, which is what 404 means, and there is no shared
    endpoint here whose 403 has to keep meaning "wrong model" specifically.
    """
    try:
        model = django_apps.get_model(app_label, model_name)
    except (LookupError, ValueError, TypeError):
        model = None
    if model is None or not site.is_registered(model):
        raise ApiError(404, "No such model.")
    return model


# ── URLs for one record / one list ──────────────────────────────────────────


def _list_url(site, panel) -> str | None:
    try:
        return reverse(
            "vantage:api-list",
            kwargs={"app_label": panel.opts.app_label, "model_name": panel.opts.model_name},
        )
    except NoReverseMatch:  # pragma: no cover - only when the API is not mounted
        return None


def _detail_url(panel, obj) -> str | None:
    try:
        return reverse(
            "vantage:api-detail",
            kwargs={
                "app_label": panel.opts.app_label,
                "model_name": panel.opts.model_name,
                "pk": obj.pk,
            },
        )
    except NoReverseMatch:  # pragma: no cover - only when the API is not mounted
        return None


def _html_detail_url(panel, obj) -> str | None:
    try:
        return reverse(f"vantage:{panel.slug}-detail", args=[obj.pk])
    except NoReverseMatch:  # pragma: no cover - only when the HTML detail page is not mounted
        return None


def _record_payload(panel, obj, request=None) -> dict[str, Any]:
    """One record, fully — the shape both retrieve and every write echo back.

    Fields hidden from the caller are not in it, on a read or on a write's echo.
    """
    return {
        "pk": json_value(obj.pk),
        "display": fieldperms.safe_label(request, obj, panel.site),
        "version": concurrency.token_for(obj),
        "url": _detail_url(panel, obj),
        "html_url": _html_detail_url(panel, obj),
        "fields": object_fields(panel, obj, hidden=fieldperms.hidden_names(request, panel)),
    }


# ── the base views ──────────────────────────────────────────────────────────


class ApiView(View):
    """Base for every endpoint in this module: authenticate, dispatch, catch.

    Deliberately does not build on :class:`vantage.views.SiteView`. That base redirects
    an anonymous caller to the HTML login page and lets ``PermissionDenied`` fall
    through to Django's own exception handling — both entirely correct for a page a
    browser is about to render, and both wrong here: a script gets a ``302`` to a login
    *page* it cannot follow usefully, or an HTML ``403``. This class answers both
    itself, in JSON, and — the reason ``dispatch`` is overridden rather than
    ``get``/``post`` wrapped individually — it is the *one* place every handler's
    exceptions are caught, so no handler below has to remember to.
    """

    site = None

    def dispatch(self, request, *args, **kwargs):
        try:
            self.authenticate(request)
            self.resolve(request, *args, **kwargs)
            method = request.method.lower()
            handler = getattr(self, method, None) if method in self.http_method_names else None
            if handler is None:
                return self.http_method_not_allowed(request, *args, **kwargs)
            return handler(request, *args, **kwargs)
        except _EarlyResponse as exc:
            return exc.response
        except ApiError as exc:
            return exc.response()
        except Http404 as exc:
            return error_response(404, str(exc) or "Not found.")
        except PermissionDenied as exc:
            # Catches vantage.tenancy.TenantRequired/TenantMismatch too - both are
            # PermissionDenied subclasses, and both belong on the same wire shape as
            # every other refusal a write can meet.
            return error_response(403, str(exc) or "You do not have permission to do that.")

    def authenticate(self, request) -> None:
        """Session auth, matching the panel: signed in, and staff.

        The same bar :class:`vantage.views.SiteView.dispatch` sets for every HTML page
        in the panel — reached by requiring ``is_staff`` here rather than by importing
        that class, because the *response* on failure has to differ (JSON here, a
        login redirect there) even though the *rule* is identical.
        """
        from django.conf import settings as django_settings

        from vantage import agents

        bearer = agents.has_bearer(request)
        if bearer:
            # A bearer header means an agent request: a bad token is a 401, and never
            # falls back to whoever the session cookie says is signed in.
            try:
                agents.authenticate_bearer(request)
            except agents.AgentAuthError as exc:
                raise ApiError(exc.status, exc.detail) from None
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            raise ApiError(401, "Authentication required.")
        if not user.is_staff:
            raise ApiError(403, "Staff access is required.")
        # API views are exempt from the CSRF middleware (see vantage.agents.guard_patterns)
        # and checked here instead: only a valid token with no session cookie skips it.
        if not (bearer and django_settings.SESSION_COOKIE_NAME not in request.COOKIES):
            failure = agents.csrf_response(request)
            if failure is not None:
                raise _EarlyResponse(failure)
        if bearer:
            agents.check_rate(request)
        # Primes the CSRF cookie on every authenticated response, GET included, so a
        # script that only ever talks to this API (and never renders the login page's
        # own <form>) still has something to send back in X-CSRFToken on its first
        # write. Cheap: get_token() is idempotent once the cookie already matches.
        if not bearer:
            get_token(request)

    def resolve(self, request, *args, **kwargs) -> None:
        """Hook: a subclass resolves whatever its URL named — a model, nothing, ..."""

    def http_method_not_allowed(self, request, *args, **kwargs) -> JsonResponse:
        response = error_response(405, "Method not allowed.")
        response["Allow"] = ", ".join(self._allowed_methods())
        return response


def _model_denied_message(panel, action: str) -> str:
    """Why this verb was refused at the model level, in the panel's own words.

    ``vantage.views.PanelView.DENIED_MESSAGES`` is the sentence the HTML page shows for
    the same refusal; read from there rather than restated; so the two can never drift
    apart.
    """
    from vantage.views import PanelView

    records = panel.get_label_plural().lower()
    message = PanelView.DENIED_MESSAGES.get(action)
    if message is None:  # pragma: no cover - every action in ACTION_FOR_METHOD has one
        return f"You do not have permission to {action} {records}."
    return str(message) % {"records": records}


class ModelApiView(ApiView):
    """Base for the endpoints that act on one registered model.

    Resolves the model and the model-level permission for the verb once, in
    :meth:`resolve` — which :class:`ApiView.dispatch` already runs inside its
    try/except, so a refusal here reports itself exactly like any other.
    """

    panel = None
    model = None
    permissions = None

    def resolve(self, request, *args, **kwargs) -> None:
        self.model = _resolve_model(
            self.site, self.kwargs.get("app_label", ""), self.kwargs.get("model_name", "")
        )
        self.panel = self.site.get_panel(self.model)
        self.permissions = get_permissions()

        from vantage import agents

        # Before the permission check: a model outside the agent's list is a 404.
        agents.check_access(request, self.panel)
        action = self.required_action(request)
        if not self.permissions.has_model_perm(request, self.model, action):
            raise ApiError(403, _model_denied_message(self.panel, action))
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            nothing = self.writes_nothing(request)
            # Fail closed: an identity that needs approval reaches only the endpoints
            # that send their write through it, or a dry run.
            agents.check_approval_route(
                request, routed=self.routes_through_approval(request), writes_nothing=nothing
            )
            # A dry run writes nothing, so it spends none of the write budget.
            if not nothing:
                agents.check_write_budget(request)

    def writes_nothing(self, request) -> bool:
        """Whether this request is a dry run (``?dry_run=1`` / ``X-Vantage-Dry-Run: 1``)."""
        from vantage import agents

        return agents.is_dry_run(request)

    def routes_through_approval(self, request) -> bool:
        """Whether this endpoint sends its write through the approval machinery.

        False unless a subclass proves it does: an update of one record is the only one.
        """
        return False

    def required_action(self, request) -> str:
        """The model-level verb this request needs before the handler is reached.

        Overridden by the endpoints whose HTTP verb does not say what they do: a bulk
        action is a ``POST`` that needs ``view`` here (the action's own permission is
        checked against it in the handler), and a saved view is a ``POST`` that writes
        no model row at all.
        """
        return ACTION_FOR_METHOD.get(request.method.upper(), "view")


# ── list + create ────────────────────────────────────────────────────────────


class ListCreateView(ModelApiView):
    """``GET`` the filtered, searched, sorted, cursor-paged list. ``POST`` a new row."""

    def get(self, request, *args, **kwargs):
        return self._list(request)

    def post(self, request, *args, **kwargs):
        return self._create(request)

    # ── list ────────────────────────────────────────────────────────────────

    def _list(self, request):
        resolved = listquery.build(self.panel, request, self.permissions, allow_tree=False)
        queryset = resolved.queryset

        columns = fieldperms.strip_hidden(request, self.panel, self._requested_fields(request))
        select, prefetch = plan_related(self.panel.model, columns)
        if select:
            queryset = queryset.select_related(*sorted(select))
        if prefetch:
            queryset = queryset.prefetch_related(*sorted(prefetch))

        queryset = with_total_ordering(queryset)
        try:
            paginator = KeysetPaginator(queryset, self._page_size(request))
        except KeysetUnsupported as exc:
            raise ApiError(
                400,
                "This list cannot be paged by cursor with its current sort: "
                f"{exc} Choose a plain, non-relation ?sort= field, or drop it to use "
                "the model's default ordering.",
            ) from exc

        try:
            page = paginator.page(request.GET.get("cursor") or None)
        except InvalidCursor as exc:
            raise ApiError(
                400, "The cursor is invalid, or does not match the current filters and sort."
            ) from exc

        rows = [
            row(
                self.panel,
                obj,
                columns,
                url=_detail_url(self.panel, obj),
                html_url=_html_detail_url(self.panel, obj),
                label=fieldperms.safe_label(request, obj, self.panel.site),
            )
            for obj in page.object_list
        ]
        return json_response(
            {
                "results": rows,
                "next": page.next_cursor,
                "previous": page.previous_cursor,
                "query": resolved.query,
                "sort": resolved.sort,
                "filters": [filter_payload(f) for f in resolved.filters],
            }
        )

    def _requested_fields(self, request) -> list[str]:
        """The columns to serialise, refused unless the panel already offers them.

        ``?fields=`` used to be split on commas and handed straight to the serialiser,
        which walked it with ``resolve_path`` — and ``resolve_path`` knows about
        Django's ``_meta`` graph, not about this panel's registry or its permissions.
        So the parameter reached anything the ORM could join to: a field the
        sensitive-field rule deliberately masks on the detail endpoint, or a
        ``__``-chain into a related model the panel never registered and the caller has
        no permission for. ``?fields=number,customer__api_token`` returned the token.

        The allowlist is the union of two answers that already exist: what the list
        page would render for this request, and what the detail endpoint would return
        for one record. Neither is widened here — asking is now bounded by showing.

        Unknown names are refused rather than dropped. A client that quietly gets back
        fewer columns than it asked for reads the absence as "no value", and the bug
        surfaces later as missing data rather than here as a mistake.
        """
        raw = request.GET.get("fields", "").strip()
        if not raw:
            return self.panel.get_list_display(request)

        wanted = [name.strip() for name in raw.split(",") if name.strip()]
        hidden = fieldperms.hidden_names(request, self.panel)
        allowed = {
            *self.panel.get_list_display(request),
            *(field.name for field in record_fields(self.panel.model) if field.name not in hidden),
        }
        unknown = [name for name in wanted if name not in allowed]
        if unknown:
            raise ApiError(
                400,
                f"Unknown field(s): {', '.join(sorted(unknown))}. "
                "Ask the schema endpoint which fields this model offers.",
            )
        return wanted

    def _page_size(self, request) -> int:
        raw = request.GET.get("page_size")
        default = self.panel.get_per_page(request)
        if not raw:
            return default
        try:
            size = int(raw)
        except ValueError:
            return default
        return max(MIN_PAGE_SIZE, min(size, MAX_PAGE_SIZE))

    # ── create ──────────────────────────────────────────────────────────────

    def _create(self, request):
        from vantage import agents

        body = WriteBody(request)
        submitted = body.require_fields()

        refuse_agent_hidden(request, self.panel, [*submitted, *body.uploaded_names])
        editable = formviews.form_editable_names(self.panel, request)
        unknown = sorted((set(submitted) | set(body.uploaded_names)) - set(editable))
        if unknown:
            raise ApiError(400, f"Unknown or read-only field(s): {', '.join(unknown)}.")

        refusal = fieldperms.unfillable_message(request, self.panel)
        if refusal:
            raise ApiError(422, refusal)

        form_class = build_form_class(self.panel, editable)
        filled = _with_field_defaults(form_class, editable, submitted)
        form = _bind(form_class, filled, body)
        dry = agents.is_dry_run(request)
        if not form.is_valid():
            if dry:
                return json_response(
                    dryrun.payload("create", valid=False, errors=form_errors(form))
                )
            return error_response(422, "Validation failed.", errors=form_errors(form))
        if dry:
            _dry_tenant_check(request, form)
            return json_response(
                dryrun.payload(
                    "create",
                    diff=dryrun.form_diff(
                        form, creating=True, hidden=fieldperms.hidden_names(request, self.panel)
                    ),
                )
            )

        obj = formviews.save_form(request, self.panel, form, change=False)
        return json_response(_record_payload(self.panel, obj, request), status=201)


# ── one record ───────────────────────────────────────────────────────────────


class RecordDetailView(ModelApiView):
    """``GET`` one record. ``PUT``/``PATCH`` it. ``DELETE`` it."""

    def _record(self, request, action: str):
        # get_object_or_404 only catches DoesNotExist; a pk of the wrong shape (a letter
        # in an integer pk) raises ValueError/TypeError from the database layer. Only
        # that lookup is mapped to 404, so a bug in a form, action or hook still surfaces.
        try:
            return formviews.get_record(
                request, self.panel, self.permissions, self.kwargs["pk"], action
            )
        except (ValueError, TypeError) as exc:
            raise Http404("Not found.") from exc

    def get(self, request, *args, **kwargs):
        obj = self._record(request, "view")
        return json_response(_record_payload(self.panel, obj, request))

    def routes_through_approval(self, request) -> bool:
        # Only an update: it ends in approvals.withhold. A DELETE does not.
        return request.method.upper() in ("PUT", "PATCH")

    def put(self, request, *args, **kwargs):
        return self._write(request, partial=False)

    def patch(self, request, *args, **kwargs):
        return self._write(request, partial=True)

    def delete(self, request, *args, **kwargs):
        obj = self._record(request, "delete")
        cascade = formviews.collect_cascade(obj)
        from vantage import agents

        if agents.is_dry_run(request):
            # The same preview the HTML delete page shows; a blocked delete is reported
            # as not valid rather than as the 409 the real delete answers with.
            blocked = {"__all__": [str(cascade.blocked_by)]} if cascade.is_blocked else {}
            return json_response(
                dryrun.payload(
                    "delete",
                    valid=not cascade.is_blocked,
                    errors=blocked,
                    cascade=dryrun.cascade_payload(cascade),
                )
            )
        if cascade.is_blocked:
            # Same status the HTML confirm page answers with on the same refusal - see
            # vantage.formviews.DeleteView.post - so a client can tell "this delete is
            # impossible" apart from every other 4xx without parsing English.
            raise ApiError(409, cascade.blocked_by)

        from vantage import audit

        # Before the delete: Model.delete() blanks the pk, so an entry written
        # afterwards would snapshot a record with no identity - the same ordering
        # vantage.formviews.DeleteView.post uses.
        audit.log_delete(request, obj)
        with transaction.atomic(using=router.db_for_write(self.panel.model)):
            obj.delete()
        return HttpResponse(status=204)

    # ── update / partial update ────────────────────────────────────────────

    def _write(self, request, *, partial: bool):
        obj = self._record(request, "change")
        body = WriteBody(request)
        submitted = body.require_fields()

        # Per caller: a field they may only read is "read-only" here exactly as it is on
        # the edit page, and one hidden from them is "unknown" — the same answer as a
        # name that does not exist, so the error cannot be used to discover it.
        refuse_agent_hidden(request, self.panel, [*submitted, *body.uploaded_names])
        editable = formviews.form_editable_names(self.panel, request)
        unknown = sorted((set(submitted) | set(body.uploaded_names)) - set(editable))
        if unknown:
            raise ApiError(400, f"Unknown or read-only field(s): {', '.join(unknown)}.")

        # PATCH touches only the names it was sent, exactly like a bound ModelForm
        # built over a subset of fields - vantage.inline.ChangeSet.build_form does the
        # same narrowing for the same reason: a partial write must not demand a value
        # for a required field nobody is touching.
        names = list(dict.fromkeys([*submitted, *body.uploaded_names])) if partial else editable
        # A PUT that leaves a sensitive field out keeps it: the client was never sent the
        # value, so it cannot be expected to send it back. Only an explicit null clears.
        secret = self.panel.get_sensitive_fields()
        values = (
            submitted
            if partial
            else {name: submitted.get(name, "" if name in secret else None) for name in editable}
        )

        from vantage import agents, approvals

        holds_all = approvals.agent_holds_all(request)
        if holds_all and not partial:
            # A PUT names every editable field. The ones a change request cannot hold
            # (relations written after the row, files) are left out rather than cleared.
            keep = set(approvals.holdable_fields(self.panel, request))
            names = [name for name in names if name in keep]
            values = {name: value for name, value in values.items() if name in keep}

        form_class = build_form_class(self.panel, names)
        form = _bind(form_class, values, body, instance=obj)
        dry = agents.is_dry_run(request)
        if not form.is_valid():
            if dry:
                return json_response(
                    dryrun.payload("update", valid=False, errors=form_errors(form))
                )
            return error_response(422, "Validation failed.", errors=form_errors(form))
        if holds_all:
            approvals.check_holdable(request, self.panel, form)

        if dry:
            return self._dry_update(request, obj, form, body, submitted, holds_all)

        note = body.note
        form.vantage_approval_note = note if isinstance(note, str) else ""
        version = body.version
        try:
            saved = formviews.save_form(
                request,
                self.panel,
                form,
                change=True,
                version=version if isinstance(version, str) else None,
            )
        except concurrency.StaleWrite as stale:
            return error_response(
                409,
                "This record was changed by someone else since you read it.",
                conflict={
                    "pk": json_value(stale.obj.pk),
                    "version": stale.token,
                    "label": fieldperms.safe_label(request, stale.obj, self.panel.site),
                    # ``submitted`` was checked against the editable names above, so
                    # nothing hidden from this caller can be in the diff.
                    "fields": concurrency.field_diff(
                        stale.obj, submitted, sensitive=self.panel.get_sensitive_fields()
                    ),
                },
            )
        pending = getattr(form, "vantage_pending", None)
        if holds_all:
            if pending is None:
                # Nothing differs from what is stored: nothing was written either.
                return json_response(_record_payload(self.panel, saved, request))
            return json_response(
                {
                    "status": "pending_approval",
                    "change_request": pending.pk,
                    "url": _approval_url(pending),
                    "fields": pending.field_names,
                    "detail": "Your change was sent for approval. It is not saved until "
                    "someone who can approve it does.",
                },
                status=202,
            )
        if pending is not None:
            # 202, not 200: part of what was sent has not been saved yet. The record in
            # the body is what is stored; ``pending`` says which fields are waiting.
            record = _record_payload(self.panel, saved, request)
            record["pending"] = _pending_payload(self.panel, pending)
            return json_response(record, status=202)
        return json_response(_record_payload(self.panel, saved, request))

    def _dry_update(self, request, obj, form, body, submitted, holds_all):
        """What this update would do, decided without saving.

        Runs the checks the real save makes that do not write: the optimistic-lock
        token (read-only), the tenancy guard, and which fields would wait for approval.
        """
        from vantage import approvals

        version = body.version if isinstance(body.version, str) else None
        try:
            if version is not None:
                concurrency.peek(obj, version)
        except concurrency.StaleWrite as stale:
            return error_response(
                409,
                "This record was changed by someone else since you read it.",
                conflict={
                    "pk": json_value(stale.obj.pk),
                    "version": stale.token,
                    "label": fieldperms.safe_label(request, stale.obj, self.panel.site),
                    "fields": concurrency.field_diff(
                        stale.obj, submitted, sensitive=self.panel.get_sensitive_fields()
                    ),
                },
            )
        _dry_tenant_check(request, form)
        diff = dryrun.form_diff(
            form, creating=False, hidden=fieldperms.hidden_names(request, self.panel)
        )
        changed = {entry["field"] for entry in diff}
        waiting = [
            name for name in approvals.guarded_for(request, self.panel, obj) if name in changed
        ]
        return json_response(
            dryrun.payload("update", diff=diff, requires_approval=waiting, version=version)
        )


def _dry_tenant_check(request, form) -> None:
    """The tenancy guard of a real save, applied to an unsaved copy."""
    from vantage.tenancy import enforce as enforce_tenant

    enforce_tenant(request, form.save(commit=False))


def _approval_url(change_request) -> str | None:
    try:
        return reverse("vantage:approval-review", args=[change_request.pk])
    except NoReverseMatch:  # pragma: no cover - only when the approvals page is not mounted
        return None


def _pending_payload(panel, change_request) -> dict[str, Any]:
    """The change request a write became, without any value a sensitive field holds."""
    from vantage.approvals import pending_message

    secret = panel.get_sensitive_fields()
    return {
        "id": change_request.pk,
        "status": change_request.status,
        "fields": change_request.field_names,
        "requested": {
            name: None if name in secret else change.get("to")
            for name, change in change_request.changes.items()
        },
        "detail": pending_message(panel, change_request),
    }


# ── schema ───────────────────────────────────────────────────────────────────


class SchemaView(ApiView):
    """Every model this caller may view, described well enough to build a client cold.

    Not a :class:`ModelApiView`: there is no one model to gate on, and the visibility
    rule is the one :class:`vantage.search.GlobalSearch.targets` already applies —
    ``visible_panels`` is the *only* way a panel enters the response, so nothing below
    has to remember to check again.
    """

    def get(self, request, *args, **kwargs):
        from vantage import agents

        models = {
            panel.opts.label_lower: model_schema(request, panel, self.permissions)
            for panel in agents.visible_panels(
                request, self.permissions.visible_panels(request, list(self.site.panels()))
            )
        }
        return json_response({"models": models})

    def resolve(self, request, *args, **kwargs) -> None:
        self.permissions = get_permissions()


def model_schema(request, panel, permissions) -> dict[str, Any]:
    """One model as this caller sees it. Shared with the OpenAPI document.

    A module function rather than a view method so :mod:`vantage.apiopenapi` describes a
    model with the very code that answers ``/_/api/schema/`` — one definition of "which
    fields, which are writable, which need approval" for both.
    """
    editable = set(formviews.form_editable_names(panel, request))
    form_class = build_form_class(panel, sorted(editable)) if editable else None
    bound = form_class.base_fields if form_class is not None else {}
    secret = panel.get_sensitive_fields()
    hidden = fieldperms.hidden_names(request, panel)

    fields = [
        field_schema(
            panel.model,
            field.name,
            form_field=bound.get(field.name),
            readonly=field.name not in editable,
            options_url=_options_url(field),
        )
        for field in record_fields(panel.model)
        if field.name not in hidden
    ]
    from vantage.approvals import guarded_for

    # For this caller: a change to one of these is answered 202 and waits. Only
    # among the fields they may write: a read-only one is refused, never held.
    held = set(guarded_for(request, panel)) & set(editable)
    for entry in fields:
        # A client building a form needs to know the field will never be read back:
        # render it empty, and send nothing (or omit it) to keep the stored value.
        entry["sensitive"] = entry["name"] in secret
        if entry["sensitive"]:
            entry.pop("initial", None)
        entry["needs_approval"] = entry["name"] in held

    return {
        "model": panel.opts.label_lower,
        "label": panel.get_label(),
        "label_plural": panel.get_label_plural(),
        "actions": sorted(permissions.allowed_actions(request, panel.model)),
        "list_url": _list_url(panel.site, panel),
        "list_display": panel.get_list_display(request),
        "list_filter": panel.get_list_filter(request),
        "list_search": panel.get_list_search(request),
        "fields": fields,
    }


def _options_url(field: Any) -> str | None:
    related = getattr(field, "related_model", None)
    if related is None:
        return None
    try:
        base = reverse("vantage:autocomplete")
    except NoReverseMatch:  # pragma: no cover - only when autocomplete is not mounted
        return None
    return f"{base}?model={related._meta.label}"


# ── mounting ────────────────────────────────────────────────────────────────


def build_urls(site) -> list:
    """Routes for ``site``: schema, OpenAPI, the per-model extras, then list/detail.

    The list and detail routes are parameterised by ``app_label``/``model_name`` rather
    than looped per panel the way :mod:`vantage.recordviews` mounts its own — a shorter
    urlconf, and it is what lets :func:`_resolve_model` be the single, testable guard
    against an unregistered model, in the same shape
    :class:`vantage.autocomplete.AutocompleteView` already uses for the same reason.
    Nothing this resolves can name a model outside ``site.panels()``: the guard runs on
    every request, not only once at mount time.

    **Order matters.** The detail route's ``<path:pk>`` is greedy, so the per-model
    sub-resources (``_actions/``, ``_views/``, ``_import/``, ``_export/``) are declared
    first, or they would be read as primary keys. The leading underscore is the same
    reserved-prefix trick the HTML routes use; a record whose primary key is literally
    one of those four names is the only thing this shadows.
    """
    from vantage import apiactions, apiagents, apiio, apiopenapi, apisaved

    prefix = "_/api/<str:app_label>/<str:model_name>/"
    bound = {"site": site}
    return [
        path("_/api/schema/", SchemaView.as_view(**bound), name="api-schema"),
        path("_/api/openapi.json", apiopenapi.OpenAPIView.as_view(**bound), name="api-openapi"),
        path(
            "_/api/_agents/runs/<path:run_key>/undo/",
            apiagents.RunUndoView.as_view(**bound),
            name="api-agent-run-undo",
        ),
        path(
            f"{prefix}_actions/",
            apiactions.ActionListView.as_view(**bound),
            name="api-actions",
        ),
        path(
            f"{prefix}_actions/<str:action_name>/",
            apiactions.ActionRunView.as_view(**bound),
            name="api-action-run",
        ),
        path(f"{prefix}_views/", apisaved.SavedViewListView.as_view(**bound), name="api-views"),
        path(
            f"{prefix}_views/<int:view_pk>/",
            apisaved.SavedViewDetailView.as_view(**bound),
            name="api-view-detail",
        ),
        path(f"{prefix}_import/", apiio.ImportView.as_view(**bound), name="api-import"),
        path(f"{prefix}_export/", apiio.ExportView.as_view(**bound), name="api-export"),
        path(prefix, ListCreateView.as_view(**bound), name="api-list"),
        path(f"{prefix}<path:pk>/", RecordDetailView.as_view(**bound), name="api-detail"),
    ]
