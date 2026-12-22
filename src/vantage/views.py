"""Panel views.

Every view is bound to a :class:`~vantage.sites.VantageSite` at URL-build time via
``as_view(site=...)``, so two mounted panels never share view state.
"""

from __future__ import annotations

import logging
from functools import cached_property

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import (
    get_language,
    get_language_bidi,
    ngettext,
)
from django.utils.translation import (
    gettext_lazy as _,
)
from django.views.decorators.csrf import csrf_protect
from django.views.generic import TemplateView

from vantage import listprefs, listquery
from vantage.actions import Selection, params_from_post, resolve_actions
from vantage.breakglass import banner as elevation_banner
from vantage.conf import vantage_settings
from vantage.export import FORMATS, stream_export
from vantage.nav import UI_THEME_COOKIE, build_nav, resolve_theme, resolve_ui_theme
from vantage.pagination import CappedPaginator
from vantage.permissions import get_permissions
from vantage.safety import (
    ImpersonationError,
    impersonating,
    read_only_reason,
    real_user,
    start_impersonation,
    stop_impersonation,
)
from vantage.sensitive import REVEAL_SECONDS, may_reveal_anything
from vantage.theme import no_flash_script, render_theme_css, resolve_preset
from vantage.topbar import topbar_context

logger = logging.getLogger(__name__)


class _SiteSettings:
    """``vantage_settings`` as seen from one site: its overrides, else the global value."""

    def __init__(self, site):
        self._site = site

    def __getattr__(self, name):
        return self._site.setting(name)


class SiteView(TemplateView):
    """Base for every view belonging to a panel."""

    site = None
    page_title = ""
    page_description = ""

    @cached_property
    def permissions(self):
        """Resolved lazily so a directly-constructed view still works in tests."""
        site = self.site
        return site.get_permissions() if site is not None else get_permissions()

    def dispatch(self, request, *args, **kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.is_staff:
            return redirect_to_login(request.get_full_path())
        denied = self.check_permission(request)
        if denied is not None:
            return denied
        return super().dispatch(request, *args, **kwargs)

    def check_permission(self, request):
        """Return a response to short-circuit with, or None to allow."""
        return None

    def _site_theme(self, key, resolved):
        """A site's own THEME/UI_THEME replaces the global default, not the visitor's cookie."""
        overrides = getattr(self.site, "_settings", {})
        if key not in overrides:
            return resolved
        cookie = self.request.COOKIES.get("vantage-theme" if key == "THEME" else UI_THEME_COOKIE)
        return cookie if cookie and cookie == resolved else overrides[key]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        ui_theme = self._site_theme("UI_THEME", resolve_ui_theme(self.request))
        context.update(
            site=self.site,
            settings=_SiteSettings(self.site) if self.site is not None else vantage_settings,
            nav=build_nav(self.site, self.request),
            permissions=self.permissions,
            path=self.request.path,
            theme=self._site_theme("THEME", resolve_theme(self.request)),
            read_only=read_only_reason(),
            impersonating=impersonating(self.request),
            real_user=real_user(self.request),
            language_code=get_language() or "en",
            is_rtl=get_language_bidi(),
            ui_theme=ui_theme,
            theme_css=render_theme_css(preset=ui_theme),
            no_flash_script=no_flash_script(),
            page_title=self.page_title,
            page_description=self.page_description,
            breadcrumbs=self.get_breadcrumbs(),
            may_reveal=may_reveal_anything(self.request, self.site),
            reveal_seconds=REVEAL_SECONDS,
            elevation=elevation_banner(self.request),
        )
        # The end of the header: the arranged controls, plus who is signed in. One
        # call rather than three keys, so authviews.shell_context cannot drift.
        context.update(topbar_context(self.site, self.request))
        return context

    def get_breadcrumbs(self) -> list[tuple[str, str | None]]:
        return []


class DashboardView(SiteView):
    template_name = "vantage/dashboard.html"
    page_title = _("Dashboard")

    def get_context_data(self, **kwargs):
        from vantage.dashboards import dashboard_context

        context = super().get_context_data(**kwargs)
        # Passing the view's resolver reuses its cached backend-capability probe
        # rather than making the dashboard work it out again.
        context.update(dashboard_context(self.site, self.request, self.permissions))
        return context


class PanelView(SiteView):
    """Base for views scoped to one registered model."""

    panel = None

    #: The action a subclass needs permission for.
    required_action = "view"

    #: One whole sentence per verb rather than one sentence with the verb slotted in.
    #: "You do not have permission to %(action)s %(records)s." would hand a translator a
    #: bare English infinitive to inflect around, and several languages cannot.
    DENIED_MESSAGES = {
        "view": _("You do not have permission to view %(records)s."),
        "add": _("You do not have permission to add %(records)s."),
        "change": _("You do not have permission to change %(records)s."),
        "delete": _("You do not have permission to delete %(records)s."),
    }

    def check_permission(self, request):
        if self.permissions.has_model_perm(request, self.panel.model, self.required_action):
            return None
        records = self.panel.get_label_plural().lower()
        message = self.DENIED_MESSAGES.get(self.required_action)
        if message is None:
            message = _("You do not have permission to %(action)s %(records)s.") % {
                "action": self.required_action,
                "records": records,
            }
        else:
            message = message % {"records": records}
        raise PermissionDenied(message)

    def get_breadcrumbs(self):
        return [(self.panel.get_label_plural(), None)]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Rendering a button the user cannot use is worse than not offering it.
        context["allowed"] = self.permissions.allowed_actions(self.request, self.panel.model)
        # Menu order is the labels' order; a format added to ``FORMATS`` without a label
        # still gets an entry rather than silently vanishing from the menu.
        context["export_formats"] = [(f, EXPORT_LABELS[f]) for f in EXPORT_LABELS if f in FORMATS]
        context["export_formats"] += [(f, f.upper()) for f in FORMATS if f not in EXPORT_LABELS]
        return context


#: Menu wording for each of ``export.FORMATS``; the order is the menu's order.
EXPORT_LABELS = {
    "csv": "CSV",
    "tsv": _("TSV (spreadsheet)"),
    "json": _("JSON (one per line)"),
    "xlsx": _("Excel (.xlsx)"),
    "pdf": "PDF",
}


class ListView(PanelView):
    template_name = "vantage/list.html"

    def get(self, request, *args, **kwargs):
        # Before anything asks the panel a question. Resolving is what arms the
        # per-list preferences for this request, and the export below reads the
        # columns, so priming here is also what keeps the file and the page identical.
        listprefs.resolve(self.panel, request)
        if request.GET.get("export") in FORMATS:
            return self.export(request)
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Run a bulk action, or render its confirmation step."""
        listprefs.resolve(self.panel, request)
        from django.contrib import messages
        from django.shortcuts import redirect

        available = {a.name: a for a in resolve_actions(self.panel, request)}
        chosen = available.get(request.POST.get("action", ""))
        if chosen is None:
            # Either a stale form or an action the user may not run. Both deserve the
            # same answer: nothing happens, and we do not say which it was.
            raise PermissionDenied(_("That action is not available."))

        selection = Selection.from_request(request)
        if selection.is_empty:
            messages.warning(request, _("Nothing was selected."))
            return redirect(request.get_full_path())

        queryset = self.build_queryset(request)[0]
        queryset = selection.apply(queryset)
        if chosen.permission is not None:
            queryset = self.permissions.filter_queryset(request, queryset, chosen.permission)
        count = queryset.count()

        if count == 0:
            messages.warning(request, _("Those records no longer match."))
            return redirect(request.get_full_path())

        if chosen.max_rows is not None and count > chosen.max_rows:
            messages.error(
                request,
                # Plural on the cap, which is the number the sentence is about; the
                # selected count is always reported as a bare figure.
                ngettext(
                    "%(action)s is limited to %(limit)s record at a time; %(count)s were selected.",
                    "%(action)s is limited to %(limit)s records at a time; "
                    "%(count)s were selected.",
                    chosen.max_rows,
                )
                % {"action": chosen.label, "limit": chosen.max_rows, "count": count},
            )
            return redirect(request.get_full_path())

        confirmed = request.POST.get("confirmed") == "1"
        params = form = None
        raw_params = params_from_post(request.POST) if chosen.form is not None else None
        if chosen.form is not None:
            # Validated here on every submit, never trusted from a previous step: the
            # confirmation card is only a convenience for filling the form in.
            form = chosen.make_form(raw_params if confirmed else None)
            if confirmed and form.is_valid():
                params = form.cleaned_data
                confirmed = True
            else:
                confirmed = False
        if (chosen.needs_confirmation() or form is not None) and not confirmed:
            return self.render_to_response(
                self.get_context_data(
                    confirming=chosen,
                    confirm_count=count,
                    confirm_scope=selection.describe(count),
                    confirm_text=chosen.confirmation_text(count),
                    confirm_selection=selection,
                    confirm_form=form,
                )
            )

        from vantage import audit, jobs

        # Under a couple of seconds of estimated work the action stays in the
        # request; over it, the work moves off and the user gets a progress row.
        if jobs.should_enqueue(chosen, count):
            job = jobs.enqueue(
                request=request,
                panel=self.panel,
                action=chosen,
                selection=selection,
                count=count,
                params=raw_params,
            )
            if job.is_terminal:
                # No worker, so it ran here. Say what happened rather than promising
                # progress on something already finished.
                messages.success(
                    request,
                    _("%(action)s: %(summary)s (%(scope)s)")
                    % {
                        "action": chosen.label,
                        "summary": job.summary,
                        "scope": selection.describe(job.total),
                    },
                )
            else:
                messages.info(
                    request,
                    _("%(action)s is running over %(scope)s.")
                    % {"action": chosen.label, "scope": selection.describe(job.total)},
                )
            return redirect(job.get_absolute_url())

        from vantage import undo

        # Armed only here, on the in-request path: a job has no toast to put a button
        # in, and building a snapshot nobody can redeem is pure cost.
        undo.arm(request, self.panel)
        result = chosen.run(self.panel, request, queryset, params)
        audit.log_action(request, self.panel.model, chosen, count)
        offered = undo.offer(request, self.panel, result.undo)
        # Report the scope that was actually resolved. Django's own admin once let
        # select-across silently fall back to page one on a destructive action.
        getattr(messages, result.level, messages.info)(
            request,
            _("%(message)s (%(scope)s)")
            % {"message": result.message, "scope": selection.describe(count)},
            extra_tags=offered.tag if offered else "",
        )
        return redirect(result.redirect or request.get_full_path())

    def build_queryset(self, request):
        """The rows the page is showing: permissions, search, filters and sort.

        Resolved by :func:`vantage.listquery.build`, which is where the composition
        lives so the export, the analytics strip, a background job's "select all
        matching" scope and the JSON API cannot disagree about which rows a list
        request means. Returns its :class:`~vantage.listquery.ListQuery`, which unpacks
        as ``queryset, base, filters, query, sort``.
        """
        return listquery.build(self.panel, request, self.permissions)

    def export(self, request):
        queryset, columns, headers, masked = self.export_parts(request)
        return stream_export(
            request.GET["export"],
            queryset,
            columns,
            headers,
            self.panel.get_label_plural(),
            masked=masked,
            panel=self.panel,
        )

    def export_parts(self, request):
        """The rows, columns, headers and masked columns of an export.

        Split out of :meth:`export` so a scheduled report, which has no browser to stream
        to, builds its file from the same answer the download button gets.
        """
        panel = self.panel
        queryset = self.build_queryset(request)[0]
        from vantage.fieldperms import strip_hidden

        # get_list_display already drops hidden columns; asked again on the line that
        # writes the file, because a file travels further than the page and a subclass
        # overriding the getter should not be able to put a hidden field in it.
        columns = strip_hidden(request, panel, panel.get_list_display(request))
        headers = [self._column_header(panel, name, None)["label"] for name in columns]
        from vantage.sensitive import is_sensitive_path

        masked = {name for name in columns if is_sensitive_path(panel, name)}
        return queryset, columns, headers, masked

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        panel = self.panel
        request = self.request

        resolved = self.build_queryset(request)
        queryset, base, filters, query, sort = resolved
        spec = listprefs.resolve(panel, request)

        if filters and spec.facets_on(request):
            from vantage.filters import apply_facet_counts

            apply_facet_counts(filters, base)

        from vantage import listviews

        # Which view of these rows. Every mode is handed the same filtered, scoped
        # queryset, so search, filters, trash and tenancy apply to a board or a map
        # exactly as they do to the table; only presentation differs below.
        mode = listviews.resolve(panel, request)
        context.update(
            panel=panel,
            sort=sort,
            query=query,
            filters=filters,
            has_active_filters=any(f.is_active for f in filters),
            analytics=self.get_analytics(spec, queryset, base=base, filters=filters),
            searchable=bool(panel.get_list_search(request)),
            patterns=panel.get_patterns(),
            showing_tree=self.showing_tree(request),
            showing_trash=self.showing_trash(request),
            trash_count=self.get_trash_count(panel, request),
            list_prefs=listprefs.panel_context(panel, request, spec),
            page_title=panel.get_label_plural(),
            list_mode=mode,
            list_modes=listviews.switcher(panel, request, mode),
            list_tabs=self.get_list_tabs_context(request, resolved),
        )
        if mode.is_table:
            context.update(self.table_context(panel, request, queryset, sort, spec))
        else:
            context.update(mode.context(request, queryset, permissions=self.permissions))
        from vantage import savedviews

        context.update(savedviews.list_context(request, panel))
        return context

    def get_list_tabs_context(self, request, resolved) -> list[dict]:
        """The pill bar: label, count, active flag and a URL that keeps the other params.

        Counts come from one ``aggregate()`` over the rows *before* the tab predicate,
        so they follow search and filters but a sibling tab never reads zero because
        another is selected.
        """
        tabs = self.panel.get_list_tabs(request)
        if not tabs:
            return []
        counts: dict[str, int] = {}
        try:
            counts = resolved.tab_base_queryset.aggregate(
                **{f"t{i}": Count("pk", filter=tab.predicate) for i, tab in enumerate(tabs)}
            )
            counts = {tab.key: counts[f"t{i}"] for i, tab in enumerate(tabs)}
        except Exception:
            logger.warning("list_tabs counts failed for %s", self.panel, exc_info=True)
        items = []
        for tab in tabs:
            params = request.GET.copy()
            params.pop("page", None)
            params.pop("cursor", None)
            if tab.predicate is None:
                params.pop(listquery.TAB_PARAM, None)
            else:
                params[listquery.TAB_PARAM] = tab.key
            query = params.urlencode()
            items.append(
                {
                    "key": tab.key,
                    "label": tab.label,
                    "count": counts.get(tab.key),
                    "active": tab.key == resolved.tab,
                    "url": f"?{query}" if query else "?",
                }
            )
        return items

    def table_context(self, panel, request, queryset, sort, spec) -> dict:
        """The grid's own context: columns, the page of rows, grouping, the footer."""
        from vantage.fieldperms import strip_hidden

        columns = strip_hidden(request, panel, panel.get_list_display(request))
        link = panel.get_list_link(request)

        paginator = CappedPaginator(
            queryset,
            panel.get_per_page(request),
            request=request,
            permissions=self.permissions,
        )
        page = paginator.get_page(request.GET.get("page"))

        headers = [self._column_header(panel, name, sort) for name in columns]
        return {
            "columns": headers,
            "card_columns": self._card_columns(panel, columns, headers),
            "rows": self._rows(panel, page.object_list, columns, link, request),
            "grouping": self.grouping(request),
            "group_options": [
                ("day", _("Day")),
                ("week", _("Week")),
                ("month", _("Month")),
                ("year", _("Year")),
            ],
            "groups": self._groups(panel, page.object_list, request),
            "timeline_field": self._timeline_field(panel),
            "page": page,
            "paginator": paginator,
            "row_count": paginator.row_count,
            "actions": resolve_actions(panel, request),
            "summary": self.get_summary(spec, queryset),
        }

    #: Grouping keys the list page accepts, mapped to the truncation to apply.
    GROUPINGS = {"day": "day", "week": "week", "month": "month", "year": "year"}

    @staticmethod
    def _timeline_field(panel) -> str | None:
        timeline = panel.get_patterns().timeline
        return timeline.field if timeline else None

    def grouping(self, request) -> str | None:
        """Which time bucket to group rows into, if any.

        Only offered when the model has a creation-ish date, and never while a tree
        is being drawn - two competing orderings would fight over the same rows.
        """
        wanted = request.GET.get("group")
        if wanted not in self.GROUPINGS or self.showing_tree(request):
            return None
        return wanted if self.panel.get_patterns().timeline else None

    def showing_tree(self, request) -> bool:
        """Whether to render the hierarchy rather than a flat page of rows."""
        return listquery.showing_tree(self.panel, request)

    def showing_trash(self, request) -> bool:
        """Whether this request is asking for the trash rather than the live list."""
        return listquery.showing_trash(self.panel, request)

    def get_trash_count(self, panel, request) -> int | str | None:
        """How many soft-deleted rows there are, or None when the model has no trash."""
        if panel.get_patterns().soft_delete is None:
            return None
        from vantage.scale import count_rows, setting

        queryset = self.permissions.filter_queryset(
            request, panel.get_trash_queryset(request), "view"
        )
        counted = count_rows(
            queryset,
            cap=int(setting("LIST_COUNT_CAP")),
            request=request,
            permissions=self.permissions,
        )
        return counted.value if counted.exact else counted.display

    @staticmethod
    def get_summary(spec, queryset):
        """The footer bar, keyed by column so the template can align it."""
        return listprefs.summary(spec, queryset)

    @staticmethod
    def get_analytics(spec, queryset, *, base=None, filters=()) -> dict:
        """Stat cards and charts over the filtered rows.

        *Which* stats and charts is the resolved spec's answer, so switching the strip
        off from the rail removes its queries and not merely its markup. ``base`` and
        ``filters`` give a trending stat its previous period.
        """
        return listprefs.analytics(spec, queryset, base=base, filters=filters)

    #: Both of these now live in :mod:`vantage.listquery`, which is what the export,
    #: the job runner and the JSON API call. Kept here as delegations because they are
    #: part of this view's tested surface and a subclass may well have overridden them.
    _search_q = staticmethod(listquery.search_q)
    _resolve_sort = staticmethod(listquery.resolve_sort)

    @staticmethod
    def _column_header(panel, name: str, sort: dict | None) -> dict:
        from vantage.introspection import resolve_path

        hops = resolve_path(panel.model, name)
        if hops:
            label = str(getattr(hops[-1].field, "verbose_name", name))
        else:
            label = name.replace("_", " ")

        from vantage.sensitive import is_sensitive_path

        sortable = listquery.is_sortable_path(panel.model, name) and not is_sensitive_path(
            panel, name
        )
        active = bool(sort and sort["path"] == name)
        return {
            "name": name,
            "label": label.capitalize(),
            "sortable": sortable,
            "active": active,
            "descending": active and sort["descending"],
            # Clicking an active ascending column flips it; anything else starts ascending.
            "next": f"-{name}" if (active and not sort["descending"]) else name,
        }

    def _rows(self, panel, objects, columns, link, request) -> list[dict]:
        """Rows for the page, indented when rendering a hierarchy."""
        db = getattr(objects, "db", None)
        objects = list(objects)
        tones = self.row_tones(panel, objects, db)

        def with_tone(row: dict) -> dict:
            row["tone"] = tones.get(row["pk"])
            return row

        if not self.showing_tree(request):
            return [with_tone(self._row(panel, obj, columns, link)) for obj in objects]

        pattern = panel.get_patterns().tree
        objects = list(objects)

        # mptt and treebeard store an orderable path, so the database already returned
        # the rows in tree order. A plain self-FK has no such column - SQL cannot order
        # parent-before-child without recursion - so the page is arranged here instead.
        # That is correct within a page and honest across them: a child whose parent
        # sits on another page renders as a root rather than being hidden.
        if not pattern.depth_field:
            objects = self._arrange(pattern, objects)

        depths = self._depths(pattern, objects)
        built = [with_tone(self._row(panel, obj, columns, link)) for obj in objects]
        for row, obj in zip(built, objects, strict=True):
            row["depth"] = depths.get(obj.pk, 0)
        return built

    def _groups(self, panel, objects, request) -> list[dict] | None:
        """Row indices where a new time bucket starts, with its label.

        Computed from the rows already fetched rather than by a second grouped query:
        the page is at most a couple of hundred rows, and a query would have to
        re-apply every filter to stay consistent with what is on screen.
        """
        bucket = self.grouping(request)
        if not bucket:
            return None

        field = panel.get_patterns().timeline.field
        groups: list[dict] = []
        previous = object()

        for index, obj in enumerate(objects):
            value = getattr(obj, field, None)
            key = self._bucket_key(value, bucket)
            if key != previous:
                groups.append({"at": index, "label": self._bucket_label(value, bucket)})
                previous = key
        return groups

    @staticmethod
    def _bucket_key(value, bucket: str):
        if value is None:
            return None
        if bucket == "day":
            return value.date() if hasattr(value, "date") else value
        if bucket == "week":
            date = value.date() if hasattr(value, "date") else value
            return date.isocalendar()[:2]
        if bucket == "month":
            return (value.year, value.month)
        return value.year

    @staticmethod
    def _bucket_label(value, bucket: str) -> str:
        if value is None:
            return str(_("No date"))
        date = value.date() if hasattr(value, "date") else value
        if bucket == "day":
            return date.strftime("%A, %d %B %Y")
        if bucket == "week":
            year, week = date.isocalendar()[:2]
            return _("Week %(week)s, %(year)s") % {"week": week, "year": year}
        if bucket == "month":
            return date.strftime("%B %Y")
        return str(date.year)

    @staticmethod
    def _arrange(pattern, objects: list) -> list:
        """Depth-first order: each row followed by its children."""
        children: dict = {}
        present = {obj.pk for obj in objects}
        roots = []
        for obj in objects:
            parent = getattr(obj, f"{pattern.parent_field}_id", None)
            if parent in present:
                children.setdefault(parent, []).append(obj)
            else:
                roots.append(obj)

        ordered: list = []
        seen: set = set()

        def walk(nodes):
            for node in nodes:
                if node.pk in seen:  # a cycle in the data must not loop here
                    continue
                seen.add(node.pk)
                ordered.append(node)
                walk(children.get(node.pk, ()))

        walk(roots)
        # Anything left is inside a cycle; showing it beats dropping it silently.
        ordered.extend(obj for obj in objects if obj.pk not in seen)
        return ordered

    @staticmethod
    def _depths(pattern, objects) -> dict:
        """How deep each row sits, without a query per row.

        mptt and treebeard already store the depth, so use it. For a plain self-FK,
        walk the parent ids present on this page: a child whose parent is on another
        page simply starts at zero, which is the honest answer rather than a
        recursive lookup per row.
        """
        if pattern.depth_field:
            return {obj.pk: getattr(obj, pattern.depth_field, 0) or 0 for obj in objects}

        parents = {obj.pk: getattr(obj, f"{pattern.parent_field}_id", None) for obj in objects}
        depths: dict = {}
        for pk in parents:
            depth, cursor, guard = 0, parents[pk], 0
            while cursor in parents and guard < 32:
                depth += 1
                cursor = parents[cursor]
                guard += 1
            depths[pk] = depth
        return depths

    #: How many columns a phone card shows when the panel does not choose.
    CARD_COLUMNS = 4

    @classmethod
    def _card_columns(cls, panel, columns: list[str], headers: list[dict]) -> dict[int, str]:
        """Column position -> label, for the columns a phone card shows (title first).

        ``card_fields`` is the same one-line choice the gallery and the board read.
        Names that are not columns of the table are skipped: a card is the table's own
        row restacked, not a second renderer.
        """
        chosen = panel.card_fields
        if chosen is None:
            shown = range(min(len(columns), cls.CARD_COLUMNS))
        else:
            shown = [i for i, name in enumerate(columns) if i == 0 or name in chosen]
        return {i: str(headers[i]["label"]) for i in shown}

    @staticmethod
    def row_tones(panel, objects, db=None) -> dict:
        """``{pk: tone}`` for the rows of one page, from ``panel.row_style``.

        One small query per rule, over this page's primary keys only, rather than an
        annotation on the list queryset: that would ride along into every count, export
        and ``GROUP BY`` the same queryset feeds. The first matching rule wins.
        """
        rules = [(q, tone) for q, tone in (panel.row_style or ()) if tone]
        pks = [obj.pk for obj in objects]
        if not rules or not pks:
            return {}
        manager = panel.model._base_manager.using(db)
        tones: dict = {}
        for q, tone in rules:
            matched = manager.filter(pk__in=[p for p in pks if p not in tones]).filter(q)
            for pk in matched.order_by().values_list("pk", flat=True):
                tones.setdefault(pk, tone)
        return tones

    @staticmethod
    def _row(panel, obj, columns: list[str], link: str) -> dict:
        from django.urls import NoReverseMatch, reverse

        from vantage.render import render_cell, table_cell

        try:
            url = reverse(f"vantage:{panel.slug}-detail", args=[obj.pk])
        except NoReverseMatch:  # pragma: no cover
            url = None

        return {
            "obj": obj,
            "pk": obj.pk,
            "url": url,
            "cells": [table_cell(render_cell(panel, obj, name), name == link) for name in columns],
        }


class DetailView(PanelView):
    """One record, read-only for now: its fields, then what points at it."""

    template_name = "vantage/detail.html"

    def get_object(self):
        from vantage.formviews import get_by_pk_or_404

        queryset = self.permissions.filter_queryset(
            self.request, self.panel.get_queryset(self.request), "view"
        )
        return get_by_pk_or_404(queryset, self.kwargs["pk"])

    def get_breadcrumbs(self):
        from django.urls import reverse

        from vantage.sensitive import safe_str

        return [
            (self.panel.get_label_plural(), reverse(self.panel.list_url_name)),
            (safe_str(self.object, self.panel.site), None),
        ]

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        from vantage.introspection import displayable_fields
        from vantage.render import render_cell

        context = super().get_context_data(**kwargs)
        obj = self.object
        panel = self.panel

        from vantage.fieldperms import access
        from vantage.sensitive import safe_str, set_password_url

        rules = access(self.request, panel)
        hidden = rules.hidden

        def password_url(name):
            url = set_password_url(panel, obj, name)
            if not rules.can_change(name):
                return None
            if url and self.permissions.has_object_perm(self.request, panel.model, "change", obj):
                return url
            return None

        fields = [
            {
                "label": str(getattr(field, "verbose_name", field.name)).capitalize(),
                # "lg" is the thumbnail box: this is the page someone opened to look
                # at the record, so a picture on it is the point rather than a marker.
                # A sensitive field is rendered masked rather than left out: knowing
                # that a customer *has* an API token is the useful half.
                "value": render_cell(panel, obj, field.name, size="lg", rich=True),
                # A password hash can never be revealed; what someone looking at it
                # actually wants is to set a new one.
                "set_password_url": password_url(field.name),
            }
            for field in displayable_fields(panel.model)
            # Not masked, absent: a hidden field's label alone says it exists.
            if field.name not in hidden
        ]

        related = self._related(obj)

        context.update(
            object=obj,
            panel=panel,
            fields=fields,
            related=related,
            # None decides by count (two or more blocks); True/False assert. See
            # ModelPanel.get_related_tabs.
            related_tabs=panel.get_related_tabs(len(related)),
            page_title=safe_str(obj, panel.site),
            object_label=safe_str(obj, panel.site),
        )
        from vantage import audit
        from vantage.historyviews import history_url

        context.update(audit.history_context(self.request, obj))
        from vantage.approvalviews import banner_context

        # What is waiting for approval on this record, if anything.
        context.update(banner_context(self.request, panel, obj))
        if context.get("history") is not None:
            # Only beside the panel it extends: the page has the same audit gate.
            context["history_url"] = history_url(panel, obj)
        return context

    #: How many related rows to preview before the panel becomes a link only.
    #: contrib.admin's inlines load every child row, which is what makes a record
    #: with fifty thousand children impossible to open. A preview plus a link costs
    #: two bounded queries per relation regardless of how many children exist.
    related_preview = 5

    def _related(self, obj) -> list[dict]:
        from vantage.introspection import reverse_relations

        blocks = []
        for rel in reverse_relations(obj._meta.model):
            accessor = rel.accessor_name
            if accessor is None:
                continue
            manager = getattr(obj, accessor, None)
            if manager is None or not hasattr(manager, "count"):
                continue

            child = rel.related_model
            if not self.permissions.has_model_perm(self.request, child, "view"):
                # Not merely hidden from view: a count is itself information, and
                # leaking "this customer has 47 orders" to someone who cannot see
                # orders is still a leak.
                continue

            registered = self.site.is_registered(child)
            child_panel = self.site.get_panel(child) if registered else None

            queryset = self.permissions.filter_queryset(self.request, manager.all(), "view")
            total = queryset.count()

            rows, columns = [], []
            if child_panel is not None:
                columns = child_panel.get_list_display(self.request)[:4]
                preview_qs = queryset
                from vantage.optimizer import plan_related

                # Only joins matter here: the preview is five rows, so a prefetch
                # would cost a query to save nothing.
                select, _prefetch = plan_related(child, columns)
                if select:
                    preview_qs = preview_qs.select_related(*sorted(select))
                rows = [
                    self._related_row(child_panel, item, columns)
                    for item in preview_qs[: self.related_preview]
                ]

            blocks.append(
                {
                    "label": str(child._meta.verbose_name_plural).capitalize(),
                    "count": total,
                    "columns": [
                        ListView._column_header(child_panel, name, None) for name in columns
                    ],
                    "rows": rows,
                    "more": max(0, total - self.related_preview),
                    "url": _related_url(self.site, rel, obj),
                }
            )
        return blocks

    def _related_row(self, child_panel, item, columns) -> dict:
        from django.urls import NoReverseMatch, reverse

        from vantage.render import render_cell, table_cell

        try:
            url = reverse(f"vantage:{child_panel.slug}-detail", args=[item.pk])
        except NoReverseMatch:  # pragma: no cover
            url = None
        link = child_panel.get_list_link(self.request)
        return {
            "obj": item,
            "url": url,
            "cells": [
                table_cell(render_cell(child_panel, item, name), name == link) for name in columns
            ],
        }


def _related_url(site, rel, obj) -> str | None:
    """A link through to the related model's list, pre-filtered to this record."""
    from django.urls import NoReverseMatch, reverse

    if not site.is_registered(rel.related_model):
        return None
    related_panel = site.get_panel(rel.related_model)
    try:
        base = reverse(related_panel.list_url_name)
    except NoReverseMatch:  # pragma: no cover
        return None
    return f"{base}?{rel.field.name}={obj.pk}"


class PageView(SiteView):
    """Renders a custom :class:`~vantage.pages.Page`."""

    page_class = None

    def get_page(self):
        return self.page_class(self.site)

    def check_permission(self, request):
        page = self.get_page()
        # A page that only exists while a feature is on is a 404 when it is off, not a
        # 403 that confirms the feature is there.
        if not getattr(page, "is_available", lambda _request: True)(request):
            raise Http404
        if page.has_permission(request):
            return None
        raise PermissionDenied(
            _("You do not have permission to view %(page)s.")
            % {"page": self.page_class.get_title()}
        )

    def post(self, request, *args, **kwargs):
        """Only for a page that defines ``post(request)``; any other is read-only."""
        handler = getattr(self.get_page(), "post", None)
        if handler is None:
            return HttpResponseNotAllowed(["GET", "HEAD"])
        return handler(request)

    def get_template_names(self):
        return self.get_page().get_template_names()

    def get_breadcrumbs(self):
        return self.get_page().get_breadcrumbs()

    def get_context_data(self, **kwargs):
        page = self.get_page()
        context = super().get_context_data(**kwargs)
        context.update(
            page=page,
            page_title=page.get_title(),
            page_description=page.description,
        )
        # The page's own keys go on top, so a page can override anything the shell
        # supplied. Its data is the reason the page exists.
        # Called once: ``setdefault`` evaluates its argument eagerly, so asking for the
        # rows inline ran every page's queries twice whether it needed them or not.
        data = page.get_context(self.request)
        context.update(data)
        # The generic renderer needs an ordered view of the data; a page with its own
        # template ignores this entirely.
        context.setdefault("page_data", _as_rows(data))
        return context


def _as_rows(data: dict) -> list[dict]:
    """Shape an arbitrary context dict for the generic page renderer.

    Scalars become stat cards and everything else becomes a labelled block, which is
    enough to make a page with no template of its own worth looking at.
    """
    rows = []
    for key, value in data.items():
        label = str(key).replace("_", " ").capitalize()
        scalar = isinstance(value, (str, int, float, bool)) or value is None
        rows.append({"key": key, "label": label, "value": value, "scalar": scalar})
    return rows


@method_decorator(csrf_protect, name="dispatch")
class ImpersonateView(SiteView):
    """Start or stop impersonating another user. POST only, superusers only.

    Defined as a real ``post`` handler rather than a ``dispatch`` override so
    ``SiteView.dispatch`` runs the authentication check first and Django's own
    method routing produces the 405 for anything else.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        from django.contrib import messages
        from django.http import HttpResponseRedirect
        from django.shortcuts import get_object_or_404
        from django.urls import reverse

        target_pk = request.POST.get("user")
        try:
            if target_pk:
                from django.contrib.auth import get_user_model

                target = get_object_or_404(get_user_model(), pk=target_pk)
                start_impersonation(request, target)
                messages.warning(
                    request,
                    _("You are now acting as %(user)s.") % {"user": target.get_username()},
                )
            else:
                actor = stop_impersonation(request)
                messages.info(request, _("Returned to %(user)s.") % {"user": actor.get_username()})
        except ImpersonationError as exc:
            messages.error(request, str(exc))

        # Validated like every other ``next`` in the panel: this form is posted by any
        # staff user (the stop branch), so an unchecked value is an open redirect.
        from django.utils.http import url_has_allowed_host_and_scheme

        target = request.POST.get("next") or ""
        if not url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            target = reverse("vantage:dashboard")
        return HttpResponseRedirect(target)


class UIThemeCssView(SiteView):
    """One preset's token stylesheet, for the account page's live preview.

    The page carries only the active preset's tokens; trying another without a reload
    means fetching its tokens, and this is that fetch - a few kilobytes, only ever asked
    for from the picker, and only for staff (SiteView's gate). The picker swaps the text
    of the page's token ``<style>`` for the response, so nothing here is applied twice.
    """

    def get(self, request, *args, name, **kwargs):
        from vantage.presets import get_presets

        if name not in get_presets():
            raise Http404(name)
        response = HttpResponse(
            render_theme_css(preset=resolve_preset(name)), content_type="text/css; charset=utf-8"
        )
        response["Cache-Control"] = "private, max-age=60"
        return response


@method_decorator(csrf_protect, name="dispatch")
class UndoView(SiteView):
    """Redeem an undo token from a toast. POST only, and CSRF-checked.

    ``csrf_protect`` explicitly rather than trusting the project's middleware list: a
    token is a capability, and redeeming one must not be something a forged form on
    another site can do even where ``CsrfViewMiddleware`` was left out.

    Answers JSON to a script that asks for it — the inline grid, which has no page to
    reload — and otherwise sets a message and redirects back, so the button is a plain
    form underneath. All the deciding happens in :func:`vantage.undo.redeem`.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        from django.contrib import messages
        from django.http import JsonResponse

        from vantage import undo

        outcome = undo.redeem(request, self.site, request.POST.get("token", ""), self.permissions)
        if "application/json" in request.headers.get("Accept", ""):
            return JsonResponse(outcome.as_json(), status=outcome.status)
        getattr(messages, outcome.level, messages.info)(request, outcome.message)
        return HttpResponseRedirect(self.next_url(request, outcome))

    def next_url(self, request, outcome) -> str:
        from django.urls import NoReverseMatch, reverse

        target = request.POST.get("next", "")
        if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return target
        if outcome.resource_key:
            try:
                return reverse(f"vantage:{outcome.resource_key.replace('.', '-')}-list")
            except NoReverseMatch:
                pass
        return reverse("vantage:dashboard")


@method_decorator(csrf_protect, name="dispatch")
class ThemeView(SiteView):
    """Persist a theme choice. Posted to by the toggle, and by the account menu.

    Answers 204 to the toggle's background ``fetch``, and redirects when the post
    carries a ``next``. The redirect is what makes the account menu's theme buttons
    work with no JavaScript at all: they are real submits, and a real submit that
    lands on a 204 leaves the user staring at a blank page.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        response = self._done(request)
        if "ui_theme" in request.POST:
            # The look and light/dark are independent choices on one endpoint; a post
            # naming one must not reset the other.
            from vantage.presets import get_presets

            name = request.POST["ui_theme"]
            if vantage_settings.UI_THEME_TOGGLE and name in get_presets():
                response.set_cookie(
                    UI_THEME_COOKIE, name, max_age=60 * 60 * 24 * 365, samesite="Lax"
                )
            elif not name:
                response.delete_cookie(UI_THEME_COOKIE)
            return response
        theme = request.POST.get("theme")
        if theme in ("light", "dark"):
            response.set_cookie("vantage-theme", theme, max_age=60 * 60 * 24 * 365, samesite="Lax")
        else:
            response.delete_cookie("vantage-theme")
        return response

    @staticmethod
    def _done(request):
        """204 for the script, a redirect for a real form submission.

        ``next`` is checked against this host before it is followed. It arrives in a
        POST body, which is not a place an attacker usually reaches, but "usually" is
        not a security argument and an open redirect out of an admin panel is a
        credible phishing hop.
        """
        target = request.POST.get("next")
        if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return HttpResponseRedirect(target)
        return HttpResponse(status=204)
