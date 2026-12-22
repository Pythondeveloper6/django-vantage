/* django-vantage runtime.
 *
 * Deliberately small and dependency-free. Anything that can be done on the server is
 * done on the server; this covers only what needs to happen in the browser.
 */
(function () {
  "use strict";

  var STORAGE_KEY = "vantage-theme";
  var TOAST_MS = 6000;

  /* ── undo toasts ────────────────────────────────────────────────────────────
   *
   * The server renders the Undo form hidden, so with no script the change simply
   * behaves as it always did. Here the form is revealed for the seconds the server
   * said remain — a duration, not a timestamp, so a skewed client clock cannot keep
   * a dead button alive — and removed when they run out. The server enforces the
   * window regardless; this only keeps the button from promising what it cannot do.
   *
   * A rendered toast submits its form normally: the page reloads with the restored
   * rows and a message saying so. A toast created by script (the inline grid, which
   * must not reload over unsaved cells) redeems by fetch and reports in place. */

  function armUndo(toast) {
    var form = toast.querySelector("[data-undo-form]");
    var remaining = parseInt(toast.getAttribute("data-undo-remaining"), 10);
    if (!form || !(remaining > 0)) return;
    form.hidden = false;
    var button = form.querySelector("button");
    var spent = false;

    var timer = setTimeout(function () {
      spent = true;
      form.remove();
      toast.removeAttribute("data-undo-remaining");
      setTimeout(function () {
        toast.remove();
      }, TOAST_MS / 3);
    }, remaining * 1000);

    form.addEventListener("submit", function (event) {
      // One press, one request. The server is idempotent anyway — a second press
      // would only be told "already undone" — but a button that visibly does
      // nothing on the second click is better than one that seems to work twice.
      if (spent) {
        event.preventDefault();
        return;
      }
      spent = true;
      clearTimeout(timer);
      if (form.hasAttribute("data-undo-fetch")) {
        event.preventDefault();
        redeemByFetch(toast, form);
      }
      // Disabled after the event, so the native submission still carries the form.
      setTimeout(function () {
        if (button) button.disabled = true;
      }, 0);
    });
  }

  function csrfToken() {
    var input = document.querySelector("input[name=csrfmiddlewaretoken]");
    if (input) return input.value;
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function redeemByFetch(toast, form) {
    var token = form.querySelector("input[name=token]").value;
    window
      .fetch(form.getAttribute("action"), {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/x-www-form-urlencoded",
          "X-CSRFToken": csrfToken(),
        },
        body: "token=" + encodeURIComponent(token),
      })
      .then(function (response) {
        return response.json().catch(function () {
          return { ok: false, message: gettext("The undo could not be completed.") };
        });
      })
      .catch(function () {
        return { ok: false, message: gettext("Could not reach the server. Nothing was undone.") };
      })
      .then(function (data) {
        form.remove();
        toast.removeAttribute("data-undo-remaining");
        toast.setAttribute("data-level", data.ok ? "success" : "error");
        var text = toast.querySelector(".v-toast-text");
        if (text) text.textContent = data.message || "";
        document.dispatchEvent(new CustomEvent("vantage:undone", { detail: data }));
        if (data.ok) {
          setTimeout(function () {
            toast.remove();
          }, TOAST_MS);
        }
      });
  }

  /* Public, for scripts that change data without a page load. ``offer`` is the
   * ``undo`` object the server put in its JSON response. */
  window.vantageUndo = {
    show: function (offer) {
      var region = document.getElementById("v-toasts");
      if (!region || !offer || !offer.token || !(offer.remaining > 0)) return null;
      var toast = document.createElement("div");
      toast.className = "v-toast";
      toast.setAttribute("data-level", "success");
      toast.setAttribute("data-undo-remaining", String(offer.remaining));

      var text = document.createElement("span");
      text.className = "v-toast-text";
      text.textContent = offer.message || "";

      var form = document.createElement("form");
      form.className = "v-toast-undo";
      form.method = "post";
      form.setAttribute("action", offer.url);
      form.setAttribute("data-undo-form", "");
      form.setAttribute("data-undo-fetch", "");
      form.hidden = true;
      var input = document.createElement("input");
      input.type = "hidden";
      input.name = "token";
      input.value = offer.token;
      var button = document.createElement("button");
      button.type = "submit";
      button.className = "v-toast-undo-button";
      button.setAttribute("aria-keyshortcuts", "Control+Z Meta+Z");
      button.textContent = gettext("Undo");
      form.appendChild(input);
      form.appendChild(button);

      var close = document.createElement("button");
      close.type = "button";
      close.className = "v-toast-close";
      close.setAttribute("aria-label", gettext("Dismiss this message"));
      close.textContent = "\u00d7";
      close.addEventListener("click", function () {
        toast.remove();
      });

      toast.appendChild(text);
      toast.appendChild(form);
      toast.appendChild(close);
      region.appendChild(toast);
      armUndo(toast);
      return toast;
    },
  };

  /* Ctrl/⌘+Z presses the newest visible Undo — but never while typing, where the
   * same keys belong to the text field, and never once the grid's keyboard
   * shortcuts have been switched off. */
  function initUndoShortcut() {
    document.addEventListener("keydown", function (event) {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
      if (event.key !== "z" && event.key !== "Z") return;
      var target = event.target;
      if (
        target &&
        (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))
      ) {
        return;
      }
      try {
        if (localStorage.getItem("vantage-grid-shortcuts") === "false") return;
      } catch (e) {
        /* No storage: the default is on. */
      }
      var forms = document.querySelectorAll(".v-toast [data-undo-form]:not([hidden])");
      if (!forms.length) return;
      var form = forms[forms.length - 1];
      event.preventDefault();
      var button = form.querySelector("button");
      if (form.requestSubmit) form.requestSubmit(button);
      else if (button) button.click();
    });
  }

  /* A <select data-submit-on-change> applies itself — the list views' field pickers.
   * The form is complete without this: its Apply button submits it. With a script the
   * button is redundant, so it is hidden and choosing an option submits instead. */
  function initSubmitOnChange() {
    document.querySelectorAll("select[data-submit-on-change]").forEach(function (select) {
      var form = select.form;
      if (!form) return;
      form.querySelectorAll("[data-submit-on-change-fallback]").forEach(function (button) {
        button.hidden = true;
      });
      select.addEventListener("change", function () {
        if (form.requestSubmit) form.requestSubmit();
        else form.submit();
      });
    });
  }

  /* The theme the page is painted in right now: "light" or "dark", never "system". */
  function currentTheme() {
    var explicit = document.documentElement.getAttribute("data-theme");
    if (explicit === "dark" || explicit === "light") return explicit;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  /* What the *user* chose, which is a third thing: "system" is a real answer and the
   * account menu offers it, even though the bar's two-state toggle cannot say it. */
  function chosenTheme() {
    try {
      var stored = localStorage.getItem(STORAGE_KEY);
      if (stored === "light" || stored === "dark") return stored;
    } catch (e) {
      /* Safari private mode. Fall through to what the server rendered. */
    }
    var explicit = document.documentElement.getAttribute("data-theme");
    return explicit === "dark" || explicit === "light" ? explicit : "system";
  }

  function paintTheme() {
    var effective = currentTheme();
    document.querySelectorAll("[data-theme-icon]").forEach(function (node) {
      node.hidden = node.getAttribute("data-theme-icon") !== effective;
    });
    var chosen = chosenTheme();
    document.querySelectorAll("[data-theme-choice]").forEach(function (node) {
      /* aria-checked inside the menu, where the buttons are menuitemradios;
       * aria-pressed on the account page, where they are ordinary toggle buttons.
       * Whichever the markup declared is the one kept in step — writing the other
       * would put two conflicting states on one control. */
      var attribute = node.hasAttribute("aria-pressed") ? "aria-pressed" : "aria-checked";
      node.setAttribute(attribute, node.getAttribute("data-theme-choice") === chosen ? "true" : "false");
    });
  }

  function applyTheme(theme, endpoint) {
    if (theme === "light" || theme === "dark") {
      document.documentElement.setAttribute("data-theme", theme);
      try {
        localStorage.setItem(STORAGE_KEY, theme);
      } catch (e) {
        /* Safari private mode throws; the cookie below still persists the choice. */
      }
    } else {
      /* "Follow the device": forget the choice rather than storing today's answer to
       * it, or the panel stops following the device the moment the device changes. */
      document.documentElement.removeAttribute("data-theme");
      try {
        localStorage.removeItem(STORAGE_KEY);
      } catch (e) {
        /* Nothing was stored, so nothing needs removing. */
      }
    }
    paintTheme();

    if (!endpoint) return;
    var body = new FormData();
    body.append("theme", theme);
    var token = document.querySelector("input[name=csrfmiddlewaretoken]");
    fetch(endpoint, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: token ? { "X-CSRFToken": token.value } : {},
    }).catch(function () {
      /* The theme is already applied and stored locally; the cookie is a nicety. */
    });
  }

  /* The look picker on the account page.
   *
   * The page carries only the active preset's tokens. Trying another means fetching its
   * stylesheet (a few kB, from the card's own data-css-url) and swapping it into the
   * token <style> in place: no reload, no second copy of any rule, and the page is
   * never between two looks. The cookie is posted afterwards, which is what the server
   * reads on the next navigation - so the next page arrives already in the new look and
   * there is nothing for a script to correct (no flash). Without a script the cards are
   * ordinary submit buttons and the endpoint redirects back.
   */
  function initUiThemePicker() {
    var picker = document.querySelector("[data-ui-theme-picker]");
    var tokens = document.head.querySelector("style");
    if (!picker || !tokens) return;
    var status = picker.querySelector("[data-ui-theme-status]");
    var cache = {};
    var pending = 0;

    function mark(name) {
      picker.querySelectorAll("[data-ui-theme-choice]").forEach(function (card) {
        card.setAttribute(
          "aria-pressed",
          card.getAttribute("data-ui-theme-choice") === name ? "true" : "false"
        );
      });
    }

    function load(card) {
      var url = card.getAttribute("data-css-url");
      if (cache[url]) return Promise.resolve(cache[url]);
      return fetch(url, { credentials: "same-origin" }).then(function (response) {
        if (!response.ok) throw new Error(response.status);
        return response.text();
      }).then(function (css) {
        cache[url] = css;
        return css;
      });
    }

    picker.querySelectorAll("[data-ui-theme-choice]").forEach(function (card) {
      card.addEventListener("click", function (event) {
        event.preventDefault();
        var name = card.getAttribute("data-ui-theme-choice");
        var ticket = ++pending;
        load(card).then(function (css) {
          if (ticket !== pending) return; /* a later click superseded this one */
          tokens.textContent = css;
          document.documentElement.setAttribute("data-ui-theme", name);
          mark(name);
          if (status) {
            status.textContent = interpolate(gettext("Look changed to %s"), [
              card.querySelector(".v-uitheme-name").textContent,
            ]);
          }
          var body = new FormData();
          body.append("ui_theme", name);
          var token = picker.querySelector("input[name=csrfmiddlewaretoken]");
          fetch(card.form.getAttribute("action"), {
            method: "POST",
            body: body,
            credentials: "same-origin",
            headers: token ? { "X-CSRFToken": token.value } : {},
          }).catch(function () {
            /* Applied for this page; the cookie is what carries it to the next. */
          });
        }).catch(function () {
          /* Could not fetch the preview, so fall back to the plain form post. */
          if (card.form.requestSubmit) card.form.requestSubmit(card);
          else card.form.submit();
        });
      });
    });
  }

  /* Move focus to the error summary a failed save just rendered.
   *
   * The server does its half correctly: the summary is role="alert", it has real text,
   * tabindex="-1" so it can receive focus, and the offending fields carry aria-invalid
   * and aria-describedby. What was missing is the last step. After a full page reload
   * focus is on <body>, so a screen-reader user is told nothing went wrong and has to
   * explore the page to discover the save failed — and a keyboard user starts tabbing
   * from the top of the document rather than at the problem.
   *
   * role="alert" alone is not enough here. It announces on insertion into a live
   * document; on a fresh page load the whole document arrives at once and there is no
   * insertion to notice. Focus is what makes it read.
   */
  function focusErrorSummary() {
    var summary = document.getElementById("v-form-summary");
    if (!summary) return;
    // preventScroll, then scroll deliberately: focusing an element near the top of a
    // long form is fine, but the browser's own jump is abrupt and lands differently
    // depending on where the summary sits.
    try {
      summary.focus({ preventScroll: true });
    } catch (err) {
      summary.focus();
    }
    if (summary.scrollIntoView) {
      summary.scrollIntoView({ block: "nearest" });
    }
  }

  function init() {
    paintTheme();
    focusErrorSummary();

    document.querySelectorAll("[data-vantage-theme-toggle]").forEach(function (button) {
      button.addEventListener("click", function () {
        applyTheme(currentTheme() === "dark" ? "light" : "dark", button.getAttribute("formaction"));
      });
    });

    /* The account menu's three-way choice, and the same control on the account page.
     * Each one is a real submit button attached to a real form, so this only has to
     * take over the reload — with no script they post and the server redirects back. */
    document.querySelectorAll("[data-theme-choice]").forEach(function (button) {
      button.addEventListener("click", function (event) {
        event.preventDefault();
        applyTheme(
          button.getAttribute("data-theme-choice"),
          button.form && button.form.getAttribute("action")
        );
      });
    });

    /* Following the device means noticing when the device changes its mind. */
    var system = window.matchMedia("(prefers-color-scheme: dark)");
    if (system.addEventListener) system.addEventListener("change", paintTheme);
    else if (system.addListener) system.addListener(paintTheme);

    initUiThemePicker();
    initSubmitOnChange();
    initPrepopulate(document);
    initShowWhen(document);
    initSidebar();
    initPhoneFilters();
    initUserMenu();

    document.querySelectorAll(".v-toast-close").forEach(function (button) {
      button.addEventListener("click", function () {
        button.closest(".v-toast").remove();
      });
    });

    // Auto-dismiss, but only what is safe to miss. An error stays until dismissed:
    // it usually names something the user still has to act on. A toast with an Undo
    // stays for exactly as long as the undo does — see armUndo.
    document
      .querySelectorAll('.v-toast:not([data-level="error"]):not([data-undo-remaining])')
      .forEach(function (toast) {
        setTimeout(function () {
          toast.remove();
        }, TOAST_MS);
      });

    document.querySelectorAll(".v-toast[data-undo-remaining]").forEach(armUndo);
    initUndoShortcut();

    initSelection();

    // "/" focuses search. WCAG 2.1.4 (Level A) requires an unmodified character
    // shortcut to be switchable off, remappable, or focus-scoped; checking
    // activeElement.tagName is an approximation of scoping, not scoping — it misses
    // contenteditable, custom comboboxes and shadow DOM. So it also honours the same
    // on/off preference the grid uses, which the cheat sheet exposes.
    document.addEventListener("keydown", function (event) {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
      // The grid writes this key through JSON.stringify, so "off" is the string
      // "false". An earlier version compared against "0", a value nothing ever
      // writes, and the toggle silenced every shortcut except this one.
      try {
        if (localStorage.getItem("vantage-grid-shortcuts") === "false") return;
      } catch (e) {
        /* No storage, no preference: the default is on. */
      }
      var active = document.activeElement;
      if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA" || active.isContentEditable)) {
        return;
      }
      var search = document.querySelector('input[type="search"]');
      if (search) {
        event.preventDefault();
        search.focus();
        search.select();
      }
    });
  }

  /* ── the account menu ──────────────────────────────────────────────────────
   *
   * The template ships a link to the account page and a panel that is `hidden`. That
   * is the whole no-JavaScript story, and it is a complete one: every option in the
   * menu, sign-out included, is on the page the link points at.
   *
   * This function is the enhancement over it. It is the only place the markup is
   * allowed to start claiming to be a menu, because until it runs, it is not one.
   *
   * What "a real menu" means here, from the WAI-ARIA menu button pattern:
   *
   *   - opens on click, on Enter and on Space, and on ArrowDown/ArrowUp — the last
   *     two land on the first and the last item respectively;
   *   - ArrowUp/ArrowDown move between items and wrap at both ends;
   *   - Home and End jump to the first and last;
   *   - Escape closes it and puts focus back on the button, which is the half people
   *     forget: closing a menu and dropping focus on <body> loses a keyboard user
   *     their place in the page entirely;
   *   - Tab is trapped, and cycles inside the menu rather than escaping it;
   *   - one tab stop, not eight: every item is tabindex="-1" and focus is moved by
   *     this code, so the menu costs a keyboard user exactly one Tab whether it is
   *     open or shut.
   */

  function initUserMenu() {
    var root = document.querySelector("[data-usermenu]");
    if (!root) return;
    var trigger = root.querySelector("[data-usermenu-trigger]");
    var panel = root.querySelector("[data-usermenu-panel]");
    if (!trigger || !panel) return;

    trigger.setAttribute("role", "button");
    trigger.setAttribute("aria-haspopup", "menu");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-controls", panel.id);

    function items() {
      var found = panel.querySelectorAll('[role="menuitem"], [role="menuitemradio"]');
      return Array.prototype.filter.call(found, function (node) {
        return !node.disabled && !node.hidden;
      });
    }

    function isOpen() {
      return !panel.hidden;
    }

    function open(index) {
      panel.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      var list = items();
      if (!list.length) return;
      list[index < 0 ? list.length + index : index].focus();
    }

    function close(refocus) {
      if (!isOpen()) return;
      panel.hidden = true;
      trigger.setAttribute("aria-expanded", "false");
      if (refocus) trigger.focus();
    }

    function move(step) {
      var list = items();
      if (!list.length) return;
      var at = Array.prototype.indexOf.call(list, document.activeElement);
      var next = at === -1 ? (step > 0 ? 0 : list.length - 1) : (at + step + list.length) % list.length;
      list[next].focus();
    }

    trigger.addEventListener("click", function (event) {
      /* A modified click is someone asking for the account page in a new tab. The
       * href is still there for exactly that, so this gets out of the way. */
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (isOpen()) close(true);
      else open(0);
    });

    trigger.addEventListener("keydown", function (event) {
      /* Space does not activate a link, and this is a link until the line above
       * turned it into a button. Enter is prevented too, or the browser follows the
       * href with the synthesised click that Enter generates. */
      if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
        event.preventDefault();
        open(0);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        open(0);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        open(-1);
      }
    });

    panel.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        close(true);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        move(1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        move(-1);
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        var list = items();
        var edge = event.key === "Home" ? list[0] : list[list.length - 1];
        if (edge) edge.focus();
      } else if (event.key === "Tab") {
        event.preventDefault();
        move(event.shiftKey ? -1 : 1);
      }
    });

    /* A click anywhere else dismisses it, without stealing focus back — the user is
     * already on their way somewhere and moving their focus would fight them. */
    document.addEventListener("click", function (event) {
      if (isOpen() && !root.contains(event.target)) close(false);
    });
  }

  var SIDEBAR_KEY = "vantage-sidebar-collapsed";

  function initSidebar() {
    var toggle = document.getElementById("v-sidebar-toggle");
    var sidebar = document.getElementById("v-sidebar");
    var shell = sidebar && sidebar.closest(".v-shell");
    if (!toggle || !sidebar || !shell) return;

    // Two behaviours behind one control, because they are the same intent at
    // different widths: on a narrow screen the sidebar is an overlay that opens and
    // shuts; on a wide one it collapses to an icon rail and stays put.
    function narrow() {
      return window.matchMedia("(max-width: 60rem)").matches;
    }

    function collapsed() {
      return shell.getAttribute("data-collapsed") === "true";
    }

    function paint() {
      var isCollapsed = collapsed();
      toggle.setAttribute("aria-expanded", isCollapsed ? "false" : "true");
      toggle.setAttribute(
        "aria-label",
        isCollapsed ? gettext("Expand navigation") : gettext("Collapse navigation")
      );
    }

    try {
      if (localStorage.getItem(SIDEBAR_KEY) === "1") {
        shell.setAttribute("data-collapsed", "true");
      }
    } catch (e) {
      /* Safari private mode. The sidebar simply starts expanded. */
    }
    paint();

    // The drawer is a disclosure, not a modal: nothing behind it is made inert, so it
    // is closed by the toggle, by Escape, by a tap outside it and by following a link.
    // Escape and a tap outside hand focus back to the toggle, which is where the user
    // opened it from; following a link is leaving the page, so focus is left alone.
    function setDrawer(open, restoreFocus) {
      sidebar.setAttribute("data-open", open ? "true" : "false");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) {
        var first = sidebar.querySelector("a[href]");
        if (first) first.focus();
      } else if (restoreFocus) {
        toggle.focus();
      }
    }

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && narrow() && sidebar.getAttribute("data-open") === "true") {
        setDrawer(false, true);
      }
    });

    document.addEventListener("click", function (event) {
      if (!narrow() || sidebar.getAttribute("data-open") !== "true") return;
      if (sidebar.contains(event.target) || toggle.contains(event.target)) return;
      setDrawer(false, false);
    });

    toggle.addEventListener("click", function () {
      if (narrow()) {
        setDrawer(sidebar.getAttribute("data-open") !== "true", true);
        return;
      }
      var next = !collapsed();
      shell.setAttribute("data-collapsed", next ? "true" : "false");
      try {
        localStorage.setItem(SIDEBAR_KEY, next ? "1" : "0");
      } catch (e) {
        /* Not persisting is survivable; not collapsing would not be. */
      }
      paint();
    });
  }

  // The filter rail is open by default, which on a phone puts a screenful of options
  // between the title and the first record. Folded here rather than in the template
  // because whether it fits is a property of the screen, not of the page; the summary
  // still says "On" when filters are applied, and without a script it simply stays open.
  function initPhoneFilters() {
    var phone = window.matchMedia("(max-width: 40rem)");
    if (!phone.matches) return;
    Array.prototype.forEach.call(document.querySelectorAll("details.v-filters"), function (el) {
      el.open = false;
    });
  }

  function initSelection() {
    var bar = document.querySelector("[data-action-bar]");
    if (!bar) return;

    var form = document.getElementById("v-action-form");
    var pageBox = form.querySelector("[data-select-page]");
    var rows = Array.prototype.slice.call(form.querySelectorAll("[data-select-row]"));
    var countEl = form.querySelector("[data-selection-count]");
    var allMatching = form.querySelector("[data-select-all-matching]");
    var allFlag = form.querySelector("[data-select-all]");
    var total = Number(bar.getAttribute("data-total") || rows.length);
    var acrossPages = false;
    var lastTouched = null;
    var phone = window.matchMedia("(max-width: 40rem)");

    // On a phone the bar is a bottom sheet, and a sheet is a dialog. It stays
    // non-modal: the checkboxes behind it are still being ticked, so trapping focus
    // inside it, or moving focus to it when it opens, would take the list away from
    // the person using it. The role is applied only while it is a sheet; on a wide
    // screen it remains the plain toolbar it always was.
    function paintSheet() {
      if (phone.matches) {
        bar.setAttribute("role", "dialog");
        bar.setAttribute("aria-modal", "false");
        bar.setAttribute("aria-label", gettext("Actions for the selected records"));
      } else {
        bar.removeAttribute("role");
        bar.removeAttribute("aria-modal");
        bar.removeAttribute("aria-label");
      }
    }

    function clear() {
      acrossPages = false;
      rows.forEach(function (row) { row.checked = false; });
      Array.prototype.forEach.call(form.querySelectorAll("[data-exclusion]"), function (el) {
        el.remove();
      });
      paint();
      // The sheet is gone, so focus goes back to the row the user was last on rather
      // than to <body>, where a keyboard user would lose their place in the list.
      var target = lastTouched || rows[0];
      if (target) target.focus();
    }

    function selected() {
      return rows.filter(function (row) { return row.checked; });
    }

    function paint() {
      var chosen = selected().length;
      bar.hidden = chosen === 0 && !acrossPages;

      if (acrossPages) {
        countEl.textContent = interpolate(gettext("All %s matching records selected"), [total]);
      } else {
        countEl.textContent = interpolate(
          ngettext("%(count)s record selected", "%(count)s records selected", chosen),
          { count: chosen },
          true
        );
      }

      // Offering "select all matching" before the page is fully ticked would be
      // ambiguous about what it adds to.
      allMatching.hidden = acrossPages || chosen === 0 || chosen < rows.length || total <= rows.length;
      allFlag.value = acrossPages ? "1" : "";

      if (pageBox) {
        pageBox.checked = chosen > 0 && chosen === rows.length;
        pageBox.indeterminate = chosen > 0 && chosen < rows.length;
      }
    }

    if (pageBox) {
      pageBox.addEventListener("change", function () {
        acrossPages = false;
        rows.forEach(function (row) { row.checked = pageBox.checked; });
        paint();
      });
    }

    var closer = bar.querySelector("[data-action-close]");
    if (closer) closer.addEventListener("click", clear);

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && phone.matches && !bar.hidden) clear();
    });
    if (phone.addEventListener) phone.addEventListener("change", paintSheet);
    paintSheet();

    rows.forEach(function (row) {
      row.addEventListener("change", function () {
        lastTouched = row;
        // Unticking a row after "select all matching" narrows the set rather than
        // discarding it: that is the common case, not an edge one.
        if (acrossPages && !row.checked) {
          var excluded = document.createElement("input");
          excluded.type = "hidden";
          excluded.name = "excluded";
          excluded.value = row.value;
          excluded.setAttribute("data-exclusion", row.value);
          form.appendChild(excluded);
        } else if (acrossPages && row.checked) {
          var stale = form.querySelector('[data-exclusion="' + row.value + '"]');
          if (stale) stale.remove();
        }
        paint();
      });
    });

    allMatching.addEventListener("click", function () {
      acrossPages = true;
      rows.forEach(function (row) { row.checked = true; });
      paint();
    });

    paint();
  }

  /* ── auto-slug / prepopulated fields ───────────────────────────────────────
   *
   * Mirrors Django's ModelAdmin.prepopulated_fields without a dependency: fills an
   * empty target input from one or more source inputs in the same form (or inline
   * formset row), never overwrites an existing value on edit, and backs off as soon
   * as the user edits the target directly. */

  function slugify(value, maxLength) {
    var text = String(value || "");
    if (text.normalize) {
      text = text.normalize("NFKD").replace(/[\u0300-\u036f]/g, "");
    }
    text = text
      .toLowerCase()
      .replace(/[^\w\s-]/g, "")
      .replace(/[-\s]+/g, "-")
      .replace(/^-+|-+$/g, "");
    if (maxLength > 0 && text.length > maxLength) {
      text = text.slice(0, maxLength).replace(/-+$/g, "");
    }
    return text;
  }

  function findSiblingField(target, sourceName) {
    var scope = target.form || document;
    var name = target.name || "";
    var dash = name.lastIndexOf("-");
    var prefix = dash !== -1 ? name.slice(0, dash + 1) : "";
    var candidates = prefix ? [prefix + sourceName, sourceName] : [sourceName];
    for (var i = 0; i < candidates.length; i++) {
      if (scope.elements && scope.elements.namedItem) {
        var named = scope.elements.namedItem(candidates[i]);
        if (named) return named.length && !named.tagName ? named[0] : named;
      }
      var selector = '[name="' + candidates[i].replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"]';
      var el = scope.querySelector(selector);
      if (el) return el;
    }
    return null;
  }

  function initPrepopulate(root) {
    var container = root && root.querySelectorAll ? root : document;
    container.querySelectorAll("[data-vantage-prepopulate-from]").forEach(function (target) {
      if (target.getAttribute("data-prepopulate-ready")) return;
      target.setAttribute("data-prepopulate-ready", "1");

      // Never overwrite an existing value on edit.
      if (String(target.value || "").trim() !== "") return;

      var rawSources = target.getAttribute("data-vantage-prepopulate-from") || "";
      var sourceNames = rawSources
        .split(",")
        .map(function (item) {
          return item.trim();
        })
        .filter(Boolean);
      if (!sourceNames.length) return;

      var sources = [];
      for (var i = 0; i < sourceNames.length; i++) {
        var found = findSiblingField(target, sourceNames[i]);
        if (found) sources.push(found);
      }
      if (!sources.length) return;

      var maxAttr =
        target.getAttribute("data-vantage-prepopulate-max") || target.getAttribute("maxlength");
      var maxLength = maxAttr ? parseInt(maxAttr, 10) : 0;
      if (!(maxLength > 0)) maxLength = 0;

      var edited = false;
      target.addEventListener("input", function () {
        edited = true;
      });

      function sync() {
        if (edited) return;
        var parts = [];
        for (var j = 0; j < sources.length; j++) {
          var val = String(sources[j].value || "").trim();
          if (val) parts.push(val);
        }
        target.value = slugify(parts.join(" "), maxLength);
      }

      sources.forEach(function (source) {
        source.addEventListener("input", sync);
        source.addEventListener("change", sync);
      });
    });
  }

  /* ── conditional fields (ModelPanel.show_when) ────────────────────────────
   *
   * A control carrying data-vantage-show-when='{"status": ["refunded"]}' is shown only
   * while every named sibling field holds one of the listed values. Hidden controls
   * stay in the form and are still submitted (a stored value is never wiped by hiding
   * it); only their HTML "required" is lifted, as the server does too. */

  function controlValue(el) {
    if (!el) return "";
    if (el.type === "checkbox") return el.checked ? "true" : "false";
    if (el.type === "radio" && el.form) {
      var on = el.form.querySelector('input[type="radio"][name="' + el.name + '"]:checked');
      return on ? on.value : "";
    }
    return String(el.value == null ? "" : el.value);
  }

  function initShowWhen(root) {
    var container = root && root.querySelectorAll ? root : document;
    container.querySelectorAll("[data-vantage-show-when]").forEach(function (control) {
      if (control.getAttribute("data-show-when-ready")) return;
      control.setAttribute("data-show-when-ready", "1");
      var rule;
      try {
        rule = JSON.parse(control.getAttribute("data-vantage-show-when"));
      } catch (e) {
        return;
      }
      var wrapper = control.closest(".v-form-field") || control;
      var wasRequired = control.required;
      var sources = [];
      Object.keys(rule).forEach(function (name) {
        var el = findSiblingField(control, name);
        if (el) sources.push({ el: el, accepted: rule[name] });
      });
      if (sources.length !== Object.keys(rule).length) return;

      function apply() {
        var show = sources.every(function (s) {
          return s.accepted.indexOf(controlValue(s.el)) !== -1;
        });
        wrapper.hidden = !show;
        control.required = show && wasRequired;
      }
      sources.forEach(function (s) {
        s.el.addEventListener("change", apply);
        s.el.addEventListener("input", apply);
      });
      apply();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  document.addEventListener("vantage:content", function (event) {
    initPrepopulate((event && event.target) || document);
    initShowWhen((event && event.target) || document);
  });
})();
