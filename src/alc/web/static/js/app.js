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
})();
