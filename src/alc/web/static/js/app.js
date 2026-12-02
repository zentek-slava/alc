// Small behaviours on top of htmx. No client-side state.
(function () {
  "use strict";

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
