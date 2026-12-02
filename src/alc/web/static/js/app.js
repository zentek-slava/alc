// Small behaviours on top of htmx: the shell (navigation drawer, tree folders, search
// palette) and a few page helpers. No client-side state beyond what is on the page.
// Safe under the Content-Security-Policy: classes, attributes and DOM calls only.
(function () {
  "use strict";

  var root = document.documentElement;

  // --- Shell: the navigation tree ------------------------------------------------------
  // A folder's chevron shows or hides its children. The server opens the current folder.
  document.addEventListener("click", function (event) {
    var toggle = event.target.closest ? event.target.closest(".tree__toggle") : null;
    if (!toggle) return;
    var group = toggle.closest(".tree__group");
    var list = group && group.querySelector(".tree__items");
    if (!list) return;
    var open = !group.classList.contains("is-open");
    group.classList.toggle("is-open", open);
    list.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
  });

  // Below 1180 px the tree is a drawer behind the menu button.
  var navToggle = document.getElementById("nav-toggle");
  function setDrawer(open) {
    root.classList.toggle("nav-open", open);
    if (!navToggle) return;
    navToggle.setAttribute("aria-expanded", String(open));
    navToggle.setAttribute("aria-label", open ? "Close navigation" : "Open navigation");
  }
  if (navToggle) {
    navToggle.addEventListener("click", function () { setDrawer(!root.classList.contains("nav-open")); });
  }

  // --- Shell: the search palette (Ctrl K / ⌘K) -----------------------------------------
  // Pages and recent Conversations by thread token, from /search.json (fetched on first
  // use). Arrow keys move, Enter opens, Escape closes and returns the focus.
  var palette = document.getElementById("palette");
  var paletteInput = document.getElementById("palette-input");
  var paletteList = document.getElementById("palette-list");
  var searchUrl = document.body.getAttribute("data-search");
  var entries = null, shown = [], active = 0, lastFocus = null, loading = false;
  var shortcut = document.querySelector("[data-shortcut]");
  if (shortcut && /Mac|iPhone|iPad/.test(navigator.platform || "")) shortcut.textContent = "⌘K";

  function node(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function paintPalette() {
    var q = paletteInput.value.trim().toLowerCase();
    shown = (entries || []).filter(function (x) { return !q || (x.title + " " + x.sub).toLowerCase().indexOf(q) >= 0; });
    active = Math.min(active, Math.max(0, shown.length - 1));
    paletteList.textContent = "";
    if (!shown.length) {
      var words = entries === null ? (loading ? "Loading…" : "Search is not available right now.") : "Nothing matches. Try a page name or a thread token.";
      paletteList.appendChild(node("li", "palette__empty", words));
      paletteInput.removeAttribute("aria-activedescendant");
      return;
    }
    var group = "";
    shown.forEach(function (x, i) {
      if (x.group !== group) {
        group = x.group;
        var head = node("li", "palette__group", group);
        head.setAttribute("role", "presentation");
        paletteList.appendChild(head);
      }
      var li = node("li", "palette__item" + (i === active ? " is-active" : ""));
      li.id = "palette-item-" + i;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", String(i === active));
      li.setAttribute("data-index", String(i));
      li.appendChild(node("span", "palette__title", x.title));
      li.appendChild(node("span", "palette__sub", x.sub));
      paletteList.appendChild(li);
    });
    paletteInput.setAttribute("aria-activedescendant", "palette-item-" + active);
    var current = document.getElementById("palette-item-" + active);
    if (current && current.scrollIntoView) current.scrollIntoView({ block: "nearest" });
  }
  function loadEntries() {
    if (entries !== null || loading || !searchUrl || !window.fetch) return;
    loading = true;
    fetch(searchUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        loading = false;
        // Only same-site paths are ever opened.
        if (data && Array.isArray(data.entries)) {
          entries = data.entries.filter(function (x) { return typeof x.href === "string" && x.href.charAt(0) === "/" && x.href.charAt(1) !== "/"; });
        }
        if (!palette.hidden) paintPalette();
      })
      .catch(function () { loading = false; if (!palette.hidden) paintPalette(); });
  }
  function openPalette() {
    if (!palette) return;
    lastFocus = document.activeElement;
    setDrawer(false);
    palette.hidden = false;
    root.classList.add("has-overlay");
    paletteInput.value = "";
    active = 0;
    loadEntries();
    paintPalette();
    paletteInput.focus();
  }
  function closePalette() {
    if (!palette || palette.hidden) return;
    palette.hidden = true;
    root.classList.remove("has-overlay");
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }
  function go(i) { if (shown[i]) window.location.assign(shown[i].href); }
  if (palette) {
    var opener = document.getElementById("search-open");
    if (opener) opener.addEventListener("click", openPalette);
    paletteInput.addEventListener("input", function () { active = 0; paintPalette(); });
    paletteList.addEventListener("click", function (event) {
      var li = event.target.closest ? event.target.closest("[data-index]") : null;
      if (li) go(+li.getAttribute("data-index"));
    });
    palette.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown") { active = Math.min(shown.length - 1, active + 1); paintPalette(); event.preventDefault(); }
      else if (event.key === "ArrowUp") { active = Math.max(0, active - 1); paintPalette(); event.preventDefault(); }
      else if (event.key === "Enter") { go(active); event.preventDefault(); }
      else if (event.key === "Tab") { event.preventDefault(); paletteInput.focus(); } // the dialog keeps the focus
    });
  }
  var scrim = document.getElementById("scrim");
  if (scrim) scrim.addEventListener("click", function () { setDrawer(false); closePalette(); });
  document.addEventListener("keydown", function (event) {
    if ((event.metaKey || event.ctrlKey) && (event.key === "k" || event.key === "K")) {
      if (!palette) return;
      event.preventDefault();
      if (palette.hidden) openPalette(); else closePalette();
    } else if (event.key === "Escape") {
      if (palette && !palette.hidden) { closePalette(); event.preventDefault(); }
      else if (root.classList.contains("nav-open")) { setDrawer(false); if (navToggle) navToggle.focus(); }
    }
  });

  // A live fragment that fails to refresh keeps its content and shows an `unknown` status.
  function markStale(event) {
    var target = event.detail && event.detail.elt;
    var live = target && target.closest ? target.closest("[data-live]") : null;
    if (live) live.classList.add("is-stale");
  }
  document.addEventListener("htmx:responseError", markStale);
  document.addEventListener("htmx:sendError", markStale);
  document.addEventListener("htmx:timeout", markStale);
  document.addEventListener("htmx:afterSwap", function (event) {
    // `elt` is the polling element; `target` may already be detached after an outerHTML swap.
    var source = event.detail.elt || event.detail.target;
    var live = source && source.closest ? source.closest("[data-live]") : null;
    if (live) live.classList.remove("is-stale");
  });

  // Escape dismisses a graph payload popover shown on focus.
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    var active = document.activeElement;
    if (active && active.classList && active.classList.contains("glabel__button")) active.blur();
  });

  // A truncated table value gets its full text: as the native tooltip for a pointer, and
  // (for row links) shown below the row while it has keyboard focus (components.css).
  function markTruncated(event) {
    var cell = event.target && event.target.closest ? event.target.closest(".table__ellipsis") : null;
    if (!cell) return;
    var cut = cell.scrollWidth > cell.clientWidth + 1;
    cell.classList.toggle("is-truncated", cut);
    if (cut) {
      var full = cell.textContent.trim();
      cell.setAttribute("title", full);
      cell.setAttribute("data-full", full);
    } else {
      cell.removeAttribute("title");
    }
  }
  document.addEventListener("mouseover", markTruncated);
  document.addEventListener("focusin", markTruncated);

  // A plain (non-htmx) form shows its submit button as busy until the next page arrives.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.hasAttribute || !form.hasAttribute("data-busy-on-submit")) return;
    var button = form.querySelector('button[type="submit"]');
    if (button) button.classList.add("is-busy");
  });
  // Coming back through the browser's history must not leave the button busy.
  window.addEventListener("pageshow", function () {
    document.querySelectorAll(".button.is-busy").forEach(function (b) { b.classList.remove("is-busy"); });
  });

  // Architecture page: graph tiles that appear with a refresh fade in; tiles that are gone
  // fade out where they stood (a copy, hidden from assistive technology). Tiles that stay
  // keep their element id, so htmx settles their position and CSS lets them glide.
  var tilesBefore = null;
  document.addEventListener("htmx:beforeSwap", function (event) {
    var target = event.detail && event.detail.target;
    if (!target || target.id !== "graph-nodes") return;
    tilesBefore = {};
    target.querySelectorAll(".gnode[id]").forEach(function (tile) { tilesBefore[tile.id] = tile; });
  });
  document.addEventListener("htmx:afterSettle", function () {
    var before = tilesBefore;
    tilesBefore = null;
    var nodes = document.getElementById("graph-nodes");
    if (!before || !nodes || !Object.keys(before).length) return;
    var seen = {};
    nodes.querySelectorAll(".gnode[id]").forEach(function (tile) {
      seen[tile.id] = true;
      if (before[tile.id]) return;
      tile.classList.add("is-entering");
      setTimeout(function () { tile.classList.remove("is-entering"); }, 300);
    });
    Object.keys(before).forEach(function (id) {
      if (seen[id]) return;
      var ghost = before[id].cloneNode(true);
      ghost.removeAttribute("id");
      ghost.removeAttribute("tabindex");
      ghost.removeAttribute("role");
      ghost.removeAttribute("aria-labelledby");
      ghost.setAttribute("aria-hidden", "true");
      ghost.querySelectorAll("[id]").forEach(function (el) { el.removeAttribute("id"); });
      ghost.classList.add("is-leaving");
      nodes.appendChild(ghost);
      setTimeout(function () { ghost.remove(); }, 300);
    });
  });

  // Toasts dismiss themselves after 4 s.
  function scheduleToasts(root) {
    root.querySelectorAll(".toast:not([data-scheduled])").forEach(function (toast) {
      toast.setAttribute("data-scheduled", "");
      setTimeout(function () {
        toast.classList.add("is-leaving");
        setTimeout(function () { toast.remove(); }, 250);
      }, 4000);
    });
  }
  document.addEventListener("DOMContentLoaded", function () { scheduleToasts(document); });
  document.addEventListener("htmx:afterSettle", function (e) { scheduleToasts(e.detail.target); });

  // Live character count under a textarea (components/field.html char_count).
  document.addEventListener("input", function (event) {
    var input = event.target;
    if (!input || !input.id) return;
    document.querySelectorAll('[data-count-for="' + input.id + '"]').forEach(function (count) {
      var max = parseInt(count.getAttribute("data-count-max"), 10);
      var n = input.value.length;
      count.textContent = n + " / " + max + " characters";
      count.classList.toggle("is-over", n > max);
    });
  });

  // Inline confirmation dialogs (components/confirm.html): Cancel and Escape close them.
  function closeConfirm(details) {
    details.removeAttribute("open");
    var summary = details.querySelector("summary");
    if (summary) summary.focus();
  }
  document.addEventListener("click", function (event) {
    var cancel = event.target.closest ? event.target.closest("[data-confirm-cancel]") : null;
    if (cancel) closeConfirm(cancel.closest("details.confirm"));
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    var open = document.activeElement && document.activeElement.closest
      ? document.activeElement.closest("details.confirm[open]") : null;
    if (open) closeConfirm(open);
  });
})();
