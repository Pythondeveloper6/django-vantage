"""Which rows does a list request mean?

One question, asked by four callers: the HTML list page, the CSV export, a background
job resolving a "select all matching" scope, and the JSON API. The answer involves
permissions, soft-delete, search, filters and sort, in that order, and getting the
order wrong is a security bug rather than a cosmetic one — scoping has to run before
anything a URL parameter can influence.

This module exists so there is exactly one place that composes them. It used to be a
method on :class:`~vantage.views.ListView`, which meant every other caller had to
construct a ``TemplateView`` and assign ``request`` to it in order to ask a question
that has nothing to do with rendering. The view still owns presentation — columns,
headers, tree indentation, the pager's markup — and delegates only this.

Nothing here renders, paginates or touches the response. Pagination is deliberately
left out: the HTML page wants numbered pages and the API wants cursors, and that is a
real difference rather than a duplication.
"""

from __future__ import annotations

from typing import NamedTuple

from django.db.models import Q, QuerySet

from vantage.filters import apply_filters, build_filters

__all__ = [
    "ListQuery",
    "build",
    "is_sortable_path",
    "resolve_sort",
    "search_q",
    "showing_trash",
    "showing_tree",
]

#: GET parameters that do not count as "the user is looking at a subset". Paging,
#: opening the trash, asking for the flat view, requesting facet counts and choosing a
#: list view (``?view=table``) all leave the row *set* alone, so none of them should
#: switch a hierarchy off.
TREE_NEUTRAL_PARAMS = frozenset({"page", "trash", "flat", "_facets", "view", "by"})


TAB_PARAM = "_tab"


class _Resolved(NamedTuple):
    """The resolved list request.

    A tuple rather than a bare queryset because two callers need the working: the facet
    engine needs ``base`` — the rows *before* filters — to compute a disjunctive count,
    since the count for an unticked option has to ignore its own filter or it always
    reads zero. And every caller that renders controls needs ``filters``, ``query`` and
    ``sort`` to show what is currently applied.
    """

    #: The rows themselves: scoped, searched, filtered and ordered.
    queryset: QuerySet
    #: The same rows with search applied but filters not, for facet counting.
    base: QuerySet
    #: The resolved :class:`~vantage.filters.Filter` objects, holding their own state.
    filters: list
    #: The search term, stripped. Empty string when there was none.
    query: str
    #: ``{"path", "descending", "order_by"}``, or ``None`` when unsorted.
    sort: dict | None


class ListQuery(_Resolved):
    """The five-field tuple, plus the tab state.

    A subclass rather than extra tuple fields so the long-standing
    ``queryset, base, filters, query, sort = build(...)`` unpacking keeps working.
    """

    #: Key of the active tab (or the default, ``predicate is None``, tab); ``None`` if no tabs.
    tab: str | None = None
    #: The rows before the tab predicate, so each pill's count honours search and filters.
    tab_base_queryset: QuerySet | None = None


def build(panel, request, permissions, *, allow_tree: bool = True) -> ListQuery:
    """Resolve ``request`` against ``panel`` into the rows it names.

    ``allow_tree`` is how a caller that has no way to *draw* a hierarchy opts out of
    being handed one. The JSON API sets it: parent-before-child ordering is a
    presentation choice that only means something next to indentation, and it costs the
    API cursor pagination, because a tree ordering is not one the keyset window can
    express.
    """
    patterns = panel.get_patterns()

    if showing_trash(panel, request):
        queryset = permissions.filter_queryset(request, panel.get_trash_queryset(request), "view")
    else:
        queryset = permissions.filter_queryset(request, panel.get_list_queryset(request), "view")
        if patterns.soft_delete and not patterns.soft_delete.manager_hides_trashed:
            # A model whose manager does not already exclude them: the list means
            # live records, and the trash is a place you go to deliberately.
            queryset = queryset.filter(patterns.soft_delete.live)

    query = request.GET.get("q", "").strip()
    if query:
        queryset = queryset.filter(search_q(panel, query, request))
        if _search_spans_multivalued(panel, request):
            queryset = queryset.distinct()

    base = queryset
    filters = build_filters(panel, request)
    queryset = apply_filters(queryset, filters)

    tab, tab_base = None, None
    tabs = panel.get_list_tabs(request)
    if tabs:
        tab_base = queryset
        chosen = next((t for t in tabs if t.key == request.GET.get(TAB_PARAM)), None)
        chosen = chosen or next((t for t in tabs if t.predicate is None), None)
        if chosen:
            tab = chosen.key
            if chosen.predicate is not None:
                queryset = queryset.filter(chosen.predicate)

    sort = resolve_sort(panel, request)
    if sort:
        queryset = queryset.order_by(*sort["order_by"])
    elif allow_tree and showing_tree(panel, request) and patterns.tree.depth_field:
        # Only the library trees have a column that sorts parent-before-child. A plain
        # self-FK is arranged in Python once the page is fetched.
        queryset = queryset.order_by(*patterns.tree.ordering)

    from vantage.readdb import routed

    queryset, base = routed(queryset, request), routed(base, request)
    tab_base = routed(tab_base, request) if tab_base is not None else None
    result = ListQuery(queryset, base, filters, query, sort)
    result.tab, result.tab_base_queryset = tab, tab_base
    return result


# ── the pieces ──────────────────────────────────────────────────────────────


def _search_paths(panel, request=None) -> list[str]:
    from vantage.fieldperms import strip_hidden
    from vantage.sensitive import strip_sensitive

    # get_list_search already drops sensitive paths; asked again here because this is
    # the line that builds the SQL, and a subclass overriding the getter should not be
    # able to turn the search box into a guessing oracle by accident.
    paths = strip_sensitive(panel, panel.get_list_search(request))
    return [
        cleaned for path in strip_hidden(request, panel, paths) if (cleaned := path.lstrip("^=@"))
    ]


def _search_spans_multivalued(panel, request=None) -> bool:
    from vantage.introspection import resolve_path

    return any(
        hop.is_multivalued
        for path in _search_paths(panel, request)
        for hop in resolve_path(panel.model, path)
    )


def search_q(panel, query: str, request=None) -> Q:
    """An OR across every searchable path, as a substring match.

    The ``^=@`` prefixes are ``contrib.admin``'s notation for anchoring a search term,
    accepted on ``search_fields`` so an adopted ``ModelAdmin`` keeps working. They are
    stripped rather than honoured here, which is the pre-existing behaviour.
    """
    combined = Q()
    for path in _search_paths(panel, request):
        combined |= Q(**{f"{path}__icontains": query})
    return combined


def is_sortable_path(model, path: str) -> bool:
    """Whether ``path`` resolves completely to a concrete single-valued field."""
    from django.contrib.contenttypes.fields import GenericForeignKey
    from django.db.models.constants import LOOKUP_SEP

    from vantage.introspection import resolve_path

    hops = resolve_path(model, path)
    if not hops or LOOKUP_SEP.join(hop.name for hop in hops) != path:
        return False
    if any(hop.is_multivalued for hop in hops):
        return False
    if not all(hop.is_joinable for hop in hops[:-1]):
        return False
    terminal = hops[-1].field
    if isinstance(terminal, GenericForeignKey):
        return False
    return bool(getattr(terminal, "concrete", False))


def resolve_sort(panel, request, allowed: list[str] | None = None) -> dict | None:
    """Validate ``?sort=`` against real, sortable field paths.

    A sort parameter goes straight into ``order_by``, so it is never trusted: anything
    that does not resolve to a concrete single-valued field is dropped. Sorting on a
    multi-valued path would silently duplicate rows.

    ``allowed`` is the set of paths this caller is willing to sort by, defaulting to the
    columns the list page is showing. The JSON API passes the fields it was asked to
    return, so a client can sort by anything it can read — the rule is the same one
    ("only what is on screen"), applied to a screen the client chose.
    """
    raw = request.GET.get("sort", "").strip()
    if not raw:
        return None

    descending = raw.startswith("-")
    path = raw.lstrip("-")
    if path not in (panel.get_list_display(request) if allowed is None else allowed):
        return None

    if not is_sortable_path(panel.model, path):
        return None

    from vantage.sensitive import is_sensitive_path

    if is_sensitive_path(panel, path):
        # Sorting is an oracle: the row order of a page sorted by a masked column, plus
        # one known value, bisects every other one. A masked column is never sortable.
        return None

    from vantage.fieldperms import is_hidden_path

    if is_hidden_path(request, panel, path):
        # The same oracle, for a field this person may not see at all.
        return None

    prefix = "-" if descending else ""
    # A tiebreaker on the primary key keeps pagination stable when the sort column has
    # duplicate values, which is the usual case for a status column.
    return {
        "path": path,
        "descending": descending,
        "order_by": [f"{prefix}{path}", "-pk"],
    }


def showing_tree(panel, request) -> bool:
    """Whether to render the hierarchy rather than a flat page of rows.

    Off while searching, filtering or sorting: those all produce a subset, and a tree
    drawn from a subset shows children whose parents are missing, which reads as
    corruption rather than as a filtered view.
    """
    patterns = panel.get_patterns()
    if patterns.tree is None or request.GET.get("flat") == "1":
        return False
    if request.GET.get("q") or request.GET.get("sort"):
        return False
    return not any(key not in TREE_NEUTRAL_PARAMS and value for key, value in request.GET.items())


def showing_trash(panel, request) -> bool:
    """Whether this request is asking for the trash rather than the live list."""
    return request.GET.get("trash") == "1" and panel.get_patterns().soft_delete is not None
