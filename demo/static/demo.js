/* The static demo's stand-in for the server (demo/build.py). Pages and htmx fragments
   are pre-rendered files; this script
   - answers every write (a POST form, an htmx POST) with a notice instead of a request,
   - drops the parameters of an htmx GET, which always points at its stored fragment,
   - opens a GET form (search, "Mark as incorrect") when its result was pre-rendered.
   The key encoding mirrors demo/build.py (query_key, sanitise, page_path). */
(function () {
  "use strict";
  var config = window.ALC_DEMO || { base: "/", pages: [] };
  var base = config.base;
  var pages = {};
  config.pages.forEach(function (p) { pages[p] = true; });

  var NOTICE = "In der Demo werden keine Änderungen gespeichert: Daten sind simuliert.";

  function toast(message) {
    var holder = document.querySelector(".toasts[data-demo]");
    if (!holder) {
      holder = document.createElement("div");
      holder.className = "toasts";
      holder.setAttribute("aria-live", "polite");
      holder.setAttribute("data-demo", "");
      document.body.appendChild(holder);
    }
    var item = document.createElement("div");
    item.className = "toast toast--amber";
    item.setAttribute("role", "status");
    var dot = document.createElement("span");
    dot.className = "status__dot";
    dot.setAttribute("aria-hidden", "true");
    var text = document.createElement("span");
    text.textContent = message;
    item.appendChild(dot);
    item.appendChild(text);
    holder.appendChild(item);
    setTimeout(function () {
      item.classList.add("is-leaving");
      setTimeout(function () { item.remove(); }, 250);
    }, 4000);
  }

  function encode(value) {
    return encodeURIComponent(value);
  }

  function sanitise(text) {
    return text.replace(/[^A-Za-z0-9.-]/g, function (c) {
      var hex = c.charCodeAt(0).toString(16).toUpperCase();
      return "_" + (hex.length < 2 ? "0" + hex : hex);
    });
  }

  function queryKey(pairs) {
    return pairs
      .map(function (p) { return [p[0], p[1]]; })
      .sort(function (a, b) {
        if (a[0] !== b[0]) return a[0] < b[0] ? -1 : 1;
        return a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0;
      })
      .map(function (p) { return encode(p[0]) + "=" + encode(p[1]); })
      .join("&");
  }

  // A pre-rendered page's path below the base, for an app path and its parameters.
  function pagePath(appPath, pairs) {
    var path = appPath.replace(/\/+$/, "");
    var query = queryKey(pairs);
    if (query) path += "/~" + sanitise(query);
    return path ? path.replace(/^\//, "") + "/" : "";
  }

  function appPath(action) {
    var url = new URL(action, window.location.href);
    var path = url.pathname;
    if (path.indexOf(base) === 0) path = "/" + path.slice(base.length);
    // A pre-rendered page's own directory ("/knowledge/") stands for the app path.
    return path.replace(/\/~[^/]*\/?$/, "").replace(/\/+$/, "") || "/";
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (form.hasAttribute("hx-post") || form.hasAttribute("hx-get")) return; // htmx below
    event.preventDefault();
    event.stopImmediatePropagation();
    if ((form.getAttribute("method") || "get").toLowerCase() !== "get") {
      toast(NOTICE);
      return;
    }
    var pairs = [];
    new FormData(form).forEach(function (value, key) {
      if (typeof value === "string" && value !== "") pairs.push([key, value]);
    });
    var target = pagePath(appPath(form.getAttribute("action") || window.location.pathname), pairs);
    if (Object.prototype.hasOwnProperty.call(pages, target)) {
      window.location.assign(base + target);
    } else {
      toast("Diese Auswahl ist in der Demo nicht vorbereitet. Daten sind simuliert.");
    }
  }, true);

  document.addEventListener("htmx:configRequest", function (event) {
    var detail = event.detail;
    if (detail.verb !== "get") {
      event.preventDefault();
      toast(NOTICE);
      return;
    }
    if (detail.path.indexOf(base + "__hx/") === 0 && detail.formData) {
      Array.from(detail.formData.keys()).forEach(function (key) { detail.formData.delete(key); });
    }
  });
})();
