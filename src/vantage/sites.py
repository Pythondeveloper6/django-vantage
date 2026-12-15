"""``VantageSite`` — the object a project configures and mounts.

``vantage.site`` is the default instance. Projects needing a second, separately-scoped
panel (a staff panel and a partner panel, say) instantiate ``VantageSite`` again and
mount it at another URL.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from weakref import WeakSet

from django.db import models

from vantage.conf import vantage_settings
from vantage.registry import Registry

if TYPE_CHECKING:
    from vantage.panels import ModelPanel

#: Every live site, so system checks can validate all of them. A ``WeakSet`` so
#: sites created inside tests are collected rather than accumulating.
all_sites: WeakSet[VantageSite] = WeakSet()


class VantageSite:
    """A mountable admin panel: a registry, a navigation tree, and custom pages."""

    def __init__(
        self,
        name: str = "vantage",
        *,
        settings: dict[str, Any] | None = None,
        title: str | None = None,
        brand_color: str | None = None,
        theme: str | None = None,
        ui_theme: str | None = None,
        nav: list | None = None,
        permissions: str | None = None,
    ) -> None:
        self.name = name
        # Per-site overrides; anything absent falls back to the global VANTAGE settings.
        explicit = {
            "SITE_TITLE": title,
            "BRAND_COLOR": brand_color,
            "THEME": theme,
            "UI_THEME": ui_theme,
            "NAV": nav,
            "PERMISSIONS": permissions,
        }
        self._settings: dict[str, Any] = {
            **(settings or {}),
            **{k: v for k, v in explicit.items() if v is not None},
        }
        self._permissions = None
        self.registry = Registry(site=self)
        self._pages: list[type] = []
        all_sites.add(self)

    @property
    def _registry(self) -> dict:
        """Django's ``autodiscover_modules(register_to=...)`` contract.

        It snapshots ``_registry`` before importing each ``panel.py`` and restores it
        if the import raises, so a broken panel module cannot leave the site half
        registered. ``AdminSite`` satisfies the same contract.
        """
        return self.registry._panels

    @_registry.setter
    def _registry(self, value: dict) -> None:
        self.registry._panels = value

    # ── model registration (delegates to the registry) ──────────────────────

    def register(self, model, panel_class=None):
        return self.registry.register(model, panel_class)

    def unregister(self, model: type[models.Model]) -> None:
        self.registry.unregister(model)

    def is_registered(self, model: type[models.Model]) -> bool:
        return self.registry.is_registered(model)

    def get_panel(self, model: type[models.Model]) -> ModelPanel:
        return self.registry.get_panel(model)

    def panels(self):
        return self.registry.panels()

    # ── custom pages ────────────────────────────────────────────────────────

    def register_page(self, page_class: type) -> type:
        """Class decorator registering a custom :class:`~vantage.pages.Page`."""
        self._pages.append(page_class)
        return page_class

    def pages(self) -> list[type]:
        return list(self._pages)

    # ── custom commands ─────────────────────────────────────────────────────

    def register_command(self, command=None, **kwargs):
        """Add an entry to the command palette.

        Accepts a ``Command``, keyword arguments, or a decorated class — the same
        three shapes ``register_page`` supports, so the two feel alike.
        """
        from vantage.palette import register_command

        return register_command(self, command, **kwargs)

    def commands(self, request):
        from vantage.palette import build_commands

        return build_commands(self, request)

    # ── mounting ────────────────────────────────────────────────────────────

    def setting(self, key: str) -> Any:
        """This site's override for ``key``, else the global ``VANTAGE`` value."""
        if key in self._settings:
            return self._settings[key]
        return getattr(vantage_settings, key)

    def get_permissions(self):
        """The resolver for this site: its own ``PERMISSIONS`` if set, else the global one."""
        if "PERMISSIONS" not in self._settings:
            from vantage.permissions import get_permissions

            return get_permissions()
        path = self._settings["PERMISSIONS"]
        # Cached per (site, setting) so reassigning the override takes effect.
        if self._permissions is None or self._permissions[0] != path:
            from django.utils.module_loading import import_string

            from vantage.permissions import PanelPermissions
            from vantage.tenancy import enforce_on

            resolved = import_string(path) if isinstance(path, str) else path
            if isinstance(resolved, type):
                resolved = resolved()
            if not isinstance(resolved, PanelPermissions):
                raise TypeError(f"Site {self.name!r} PERMISSIONS must be a PanelPermissions.")
            self._permissions = (path, enforce_on(resolved))
        return self._permissions[1]

    @property
    def title(self) -> str:
        return self.setting("SITE_TITLE")

    def get_urls(self) -> list:
        from vantage import urls as vantage_urls

        return vantage_urls.build(self)

    @property
    def urls(self):
        from vantage import agents, external, twofactor

        # Here as well as in vantage.urls.build: a subclass's get_urls() may add routes
        # after super()'s, and those are behind the two-factor gate too.
        return (
            twofactor.guard_patterns(
                agents.guard_patterns(external.guard_patterns(self.get_urls()))
            ),
            "vantage",
            self.name,
        )


#: The default site. Import this, not the class, unless you need a second panel.
site = VantageSite()
