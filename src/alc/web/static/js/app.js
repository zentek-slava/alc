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
